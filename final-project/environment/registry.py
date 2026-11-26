"""Serve a prebuilt OCI catalog and log response-body bytes for each request."""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import threading
import time
from urllib.parse import urlsplit

from images.build import blob_path

REQUEST = re.compile(r"/v2/payload-(\d+)/(manifests|blobs)/([a-z0-9:_-]+)")


def byte_range(header, size):
    match = re.fullmatch(r"bytes=(\d*)-(\d*)", header)
    if not match or not any(match.groups()) or size == 0:
        raise ValueError("Unsupported byte range")
    first, last = match.groups()
    if not first:
        if int(last) == 0:
            raise ValueError("Empty suffix")
        return max(0, size - int(last)), size - 1
    start = int(first)
    end = min(size - 1, int(last)) if last else size - 1
    if start > end:
        raise ValueError("Unsatisfiable byte range")
    return start, end


class Registry(ThreadingHTTPServer):
    def __init__(self, address, bundle, events, bind_and_activate=True):
        self.bundle = bundle
        self.catalog = json.loads((bundle / "catalog.json").read_text())
        self.events = events
        self.event_lock = threading.Lock()
        super().__init__(address, RegistryRequest, bind_and_activate)

    def resolve(self, repository, kind, reference):
        images = self.catalog["images"].get(repository, {})
        if not images:
            return None, None, None
        if kind == "manifests":
            if reference in ("full-pull", "lazy-loading"):
                reference = images.get(reference.replace("-", "_"), {}).get("digest", "")
            media_type = images["manifests"].get(reference)
            if media_type is None:
                return None, None, None
        else:
            media_type = "application/octet-stream"
        try:
            path = blob_path(self.bundle, reference)
        except ValueError:
            return None, None, None
        return path, reference, media_type


class RegistryRequest(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args):
        pass

    def do_HEAD(self):
        self.serve()

    def do_GET(self):
        self.serve()

    def serve(self):
        started = time.monotonic_ns()
        status, sent = 404, 0
        digest = None
        path = urlsplit(self.path).path
        requested_range = self.headers.get("Range")
        try:
            if path == "/v2/":
                status = 200
                self.respond(status)
                return
            match = REQUEST.fullmatch(path)
            if not match:
                self.respond(status)
                return
            blob, digest, media_type = self.server.resolve(*match.groups())
            if not blob or not blob.is_file():
                self.respond(status)
                return
            size = blob.stat().st_size
            start, end = 0, size - 1
            content_range = None
            status = 200
            if requested_range:
                try:
                    start, end = byte_range(requested_range, size)
                except ValueError:
                    status = 416
                    self.respond(status, content_range=f"bytes */{size}")
                    return
                status = 206
                content_range = f"bytes {start}-{end}/{size}"
            length = end - start + 1
            self.respond(status, length, digest, media_type, content_range)
            if self.command == "GET":
                with blob.open("rb") as stream:
                    stream.seek(start)
                    while sent < length:
                        data = stream.read(min(length - sent, 256 * 1024))
                        if not data:
                            raise OSError("Registry blob ended before its declared length")
                        self.wfile.write(data)
                        sent += len(data)
        except (ConnectionError, TimeoutError):
            self.close_connection = True
        finally:
            event = {"method": self.command, "path": path, "digest": digest, "status": status,
                     "range": requested_range, "bytes": sent, "start_ns": started,
                     "end_ns": time.monotonic_ns()}
            with self.server.event_lock, self.server.events.open("a") as stream:
                stream.write(json.dumps(event) + "\n")

    def respond(self, status, length=0, digest=None, media_type=None, content_range=None):
        self.send_response(status)
        self.send_header("Docker-Distribution-API-Version", "registry/2.0")
        self.send_header("Content-Length", str(length))
        self.send_header("Accept-Ranges", "bytes")
        if digest:
            self.send_header("Docker-Content-Digest", digest)
            self.send_header("ETag", f'"{digest}"')
        if media_type:
            self.send_header("Content-Type", media_type)
        if content_range:
            self.send_header("Content-Range", content_range)
        self.end_headers()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("events", type=Path)
    parser.add_argument("--bind", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=5000)
    args = parser.parse_args()
    with Registry((args.bind, args.port), args.bundle, args.events) as registry:
        registry.serve_forever()


if __name__ == "__main__":
    main()
