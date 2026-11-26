"""Persist the resolved experiment and an append-only record of each attempt."""
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import uuid

from .config import identifier


def write_json(path, record):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(record, indent=2, allow_nan=False) + "\n")
    temporary.replace(path)


def append_record(path, record):
    with path.open("a") as stream:
        stream.write(json.dumps(record, allow_nan=False) + "\n")
        stream.flush()
        os.fsync(stream.fileno())


def read_records(path):
    if path.exists():
        with path.open("rb") as stream:
            for line in stream:
                if line.endswith(b"\n"):
                    yield json.loads(line)


class Results:
    def __init__(self, base, config, resume=None):
        self.config = config
        self.config_id = identifier(config)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        self.path = (resume or base / config["profile"] / self.config_id[:16]
                     / f"{stamp}-{uuid.uuid4().hex[:8]}").resolve()
        if resume is None:
            self.path.mkdir(parents=True)
            write_json(self.path / "resolved-config.json", config)
        else:
            saved = json.loads((self.path / "resolved-config.json").read_text())
            if identifier(saved) != self.config_id:
                raise ValueError("Resume requires the same resolved experiment configuration")
        self.trial_file = self.path / "trials.jsonl"

    @contextmanager
    def lock(self):
        with (self.path / ".lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RuntimeError(f"Run is already active: {self.path}") from None
            # An interrupted append can leave a partial line. Retain complete records.
            if self.trial_file.exists():
                with self.trial_file.open("rb+") as stream:
                    while True:
                        start = stream.tell()
                        line = stream.readline()
                        if not line or not line.endswith(b"\n"):
                            stream.truncate(start)
                            break
            yield

    def record(self, event, **fields):
        append_record(self.trial_file, {
            "event": event, "at_utc": datetime.now(timezone.utc).isoformat(), **fields,
        })

    def completed(self):
        return {row["pair_id"] for row in read_records(self.trial_file)
                if row["event"] == "pair_complete"}

    def save_manifest(self, metadata, compatible_implementations=()):
        path = self.path / "manifest.json"
        manifest = {"config_id": self.config_id, **metadata}
        if not path.exists():
            write_json(path, manifest)
            return
        original = json.loads(path.read_text())
        old_implementation = original.get("implementation_id")
        fields = {key for key in original.keys() | manifest.keys()
                  if key not in original or key not in manifest or original[key] != manifest[key]}
        if old_implementation in compatible_implementations:
            fields.discard("implementation_id")
        if fields:
            raise ValueError("Cannot resume this run. Changed manifest fields: "
                             + ", ".join(sorted(fields)))
