"""Build deterministic scratch OCI images and a read-only registry catalog."""
import argparse
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import platform
import random
import shutil
import subprocess
import tarfile
import tempfile

from runner.config import canonical_json, identifier, load_profile

INDEX = "application/vnd.oci.image.index.v1+json"
MANIFEST = "application/vnd.oci.image.manifest.v1+json"
CONFIG = "application/vnd.oci.image.config.v1+json"
LAYER = "application/vnd.oci.image.layer.v1.tar+gzip"
CHUNK = 1024 * 1024


def blob_path(layout, digest):
    algorithm, value = digest.split(":", 1)
    if algorithm != "sha256" or len(value) != 64 or any(c not in "0123456789abcdef" for c in value):
        raise ValueError(f"Invalid OCI digest: {digest}")
    return layout / "blobs" / algorithm / value


def write_blob(layout, data, media_type):
    digest = f"sha256:{hashlib.sha256(data).hexdigest()}"
    blob_path(layout, digest).write_bytes(data)
    return {"digest": digest, "size": len(data), "mediaType": media_type}


def write_layer(layout, name, source, mode):
    path = layout / "layer.tmp"
    with path.open("wb") as output:
        with gzip.GzipFile(filename="", mode="wb", fileobj=output, mtime=0) as compressed:
            with tarfile.open(fileobj=compressed, mode="w|", format=tarfile.USTAR_FORMAT) as tar:
                member = tarfile.TarInfo(name)
                member.size = source.stat().st_size
                member.mode = mode
                with source.open("rb") as stream:
                    tar.addfile(member, stream)
    with path.open("rb") as stream:
        digest = "sha256:" + hashlib.file_digest(stream, "sha256").hexdigest()
    size = path.stat().st_size
    with gzip.open(path, "rb") as stream:
        diff_id = "sha256:" + hashlib.file_digest(stream, "sha256").hexdigest()
    path.rename(blob_path(layout, digest))
    return {"digest": digest, "size": size, "mediaType": LAYER}, diff_id


def write_payload(path, size_mib, seed):
    generator = random.Random(seed)
    with path.open("wb") as stream:
        for _ in range(size_mib):
            stream.write(generator.randbytes(CHUNK))


def make_layout(layout, reader, payload, architecture):
    (layout / "blobs" / "sha256").mkdir(parents=True)
    (layout / "oci-layout").write_text('{"imageLayoutVersion":"1.0.0"}\n')
    executable, executable_id = write_layer(layout, "reader", reader, 0o755)
    data, data_id = write_layer(layout, "payload.bin", payload, 0o444)
    config = write_blob(layout, canonical_json({
        "architecture": architecture, "os": "linux", "config": {"Entrypoint": ["/reader"]},
        "rootfs": {"type": "layers", "diff_ids": [executable_id, data_id]},
    }).encode(), CONFIG)
    image = write_blob(layout, canonical_json({
        "schemaVersion": 2, "mediaType": MANIFEST, "config": config,
        "layers": [executable, data],
    }).encode(), MANIFEST)
    image["platform"] = {"architecture": architecture, "os": "linux"}
    (layout / "index.json").write_text(canonical_json({
        "schemaVersion": 2, "mediaType": INDEX, "manifests": [image],
    }))
    return image, [executable, data]


def layout_root(layout):
    index = json.loads((layout / "index.json").read_text())
    entries = index["manifests"]
    if len(entries) == 1:
        return entries[0]
    # Some OCI exporters expose platform and SOCI descriptors directly in index.json.
    index["mediaType"] = INDEX
    return write_blob(layout, canonical_json(index).encode(), INDEX)


def index_manifests(layout, descriptor):
    document = json.loads(blob_path(layout, descriptor["digest"]).read_text())
    yield descriptor
    for entry in document.get("manifests", []):
        yield from index_manifests(layout, entry)


def build_inputs(config, architecture):
    lazy = config["strategies"]["lazy_loading"]
    return {
        "architecture": architecture,
        "layer_format": config["image"]["layer_format"],
        "payload_seed": config["workload"]["payload_seed"],
        "span_size_mib": lazy["span_size_mib"],
        "min_layer_size_mib": lazy["min_layer_size_mib"],
        "index_manifest_version": lazy["index_manifest_version"],
        "builder_source_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "reader_source_sha256": hashlib.sha256(
            (Path(__file__).resolve().parents[1] / "benchmark/read_payload.c").read_bytes()
        ).hexdigest(),
    }


def native_architecture():
    architecture = {"aarch64": "arm64", "arm64": "arm64", "x86_64": "amd64"}.get(platform.machine())
    if architecture is None:
        raise ValueError(f"Unsupported architecture: {platform.machine()}")
    return architecture


def build(config, destination):
    if platform.system() != "Linux":
        raise RuntimeError("Build the static container reader inside the Linux VM")
    architecture = native_architecture()
    inputs = build_inputs(config, architecture)
    destination = destination.resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        raise FileExistsError(f"Image catalog already exists: {destination}")
    with tempfile.TemporaryDirectory(prefix=".images-", dir=destination.parent) as temporary:
        workspace = Path(temporary)
        reader = workspace / "reader"
        source = Path(__file__).resolve().parents[1] / "benchmark/read_payload.c"
        subprocess.run(["cc", "-O2", "-Wall", "-Wextra", "-static", str(source), "-o", str(reader)], check=True)
        bundle = workspace / "bundle"
        (bundle / "blobs" / "sha256").mkdir(parents=True)
        catalog = {"build_inputs": inputs, "build_id": identifier(inputs), "images": {}}
        for size in sorted({case["payload_size_mib"] for case in config["cases"]}):
            print(f"Building {size} MiB application image", flush=True)
            original, converted = workspace / "original", workspace / "converted"
            payload = workspace / "payload"
            write_payload(payload, size, inputs["payload_seed"])
            full, layers = make_layout(original, reader, payload, architecture)
            if layers[-1]["size"] < inputs["min_layer_size_mib"] * CHUNK:
                raise ValueError(f"{size} MiB payload layer is below the SOCI indexing threshold")
            subprocess.run([
                "soci", "convert", "--standalone", "--format", "oci-dir",
                "--span-size", str(inputs["span_size_mib"] * CHUNK),
                "--min-layer-size", str(inputs["min_layer_size_mib"] * CHUNK),
                str(original), str(converted),
            ], check=True)
            lazy = layout_root(converted)
            lazy_entries = list(index_manifests(converted, lazy))
            matching = []
            for entry in lazy_entries:
                document = json.loads(blob_path(converted, entry["digest"]).read_text())
                if [item["digest"] for item in document.get("layers", [])] == [item["digest"] for item in layers]:
                    matching.append(entry)
            if not matching or lazy["digest"] == full["digest"]:
                raise RuntimeError("SOCI conversion did not yield a distinct artifact with matching layers")
            for layout in (original, converted):
                for blob in (layout / "blobs" / "sha256").iterdir():
                    target = bundle / "blobs" / "sha256" / blob.name
                    if not target.exists():
                        os.link(blob, target)
            catalog["images"][str(size)] = {
                "full_pull": full, "lazy_loading": lazy, "layers": layers,
                "manifests": {entry["digest"]: entry["mediaType"] for entry in [full, *lazy_entries]},
            }
            payload.unlink()
            shutil.rmtree(original)
            shutil.rmtree(converted)
        catalog["tools"] = {
            name: subprocess.check_output(command, text=True).strip()
            for name, command in {"cc": ["cc", "--version"], "soci": ["soci", "--version"]}.items()
        }
        (bundle / "catalog.json").write_text(json.dumps(catalog, indent=2) + "\n")
        bundle.rename(destination)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("config/experiment.json"))
    parser.add_argument("--profile", default="main")
    parser.add_argument("--out", type=Path, default=Path(".build/images"))
    args = parser.parse_args()
    try:
        build(load_profile(args.config, args.profile), args.out)
    except (ValueError, RuntimeError, OSError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Image build failed: {error}\n")


if __name__ == "__main__":
    main()
