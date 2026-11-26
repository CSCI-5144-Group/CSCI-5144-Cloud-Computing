"""Run each cold/warm sequence with private containerd and SOCI state."""
from contextlib import contextmanager
from pathlib import Path
import re
import selectors
import socket
import subprocess
import tempfile
import time

from .network import REGISTRY_ADDRESS, stop


def wait_socket(path, process):
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"Daemon exited before opening {path.name}; see sequence logs")
        with socket.socket(socket.AF_UNIX) as connection:
            try:
                connection.connect(str(path))
                return
            except OSError:
                time.sleep(0.1)
    raise RuntimeError(f"Timed out waiting for {path.name}; see sequence logs")


def socket_config(root, use_soci):
    # Config v2 works with containerd 1.x and is migrated by containerd 2.x.
    config = f'''version = 2
root = "{root / "containerd"}"
state = "{root / "state"}"
disabled_plugins = ["io.containerd.grpc.v1.cri"]

[grpc]
address = "{root / "ctr.sock"}"
'''
    if use_soci:
        config += f'''
[proxy_plugins.soci]
type = "snapshot"
address = "{root / "soci.sock"}"
'''
    return config


def snapshotter_config(root, background_fetch):
    disabled = str(not background_fetch).lower()
    # SOCI parses mirror targets as URLs, while the resolver key is host:port.
    return f'''[content_store]
type = "containerd"
containerd_address = "{root / "ctr.sock"}"

[background_fetch]
disable = {disabled}

[blob]
force_single_range_mode = true

[resolver.host."{REGISTRY_ADDRESS}"]
[[resolver.host."{REGISTRY_ADDRESS}".mirrors]]
host = "http://{REGISTRY_ADDRESS}"
insecure = true
'''


def write_nerdctl_config(root):
    # Select HTTP for the private registry without changing system-wide registry settings.
    hosts_dir = root / "registry-hosts"
    registry_dir = hosts_dir / REGISTRY_ADDRESS
    registry_dir.mkdir(parents=True)
    url = f"http://{REGISTRY_ADDRESS}"
    (registry_dir / "hosts.toml").write_text(
        f'server = "{url}"\n\n[host."{url}"]\ncapabilities = ["pull", "resolve"]\n'
    )
    config = root / "nerdctl.toml"
    config.write_text(f'hosts_dir = ["{hosts_dir}"]\n')
    return config


def soci_mounts(root):
    mounts = []
    for line in Path("/proc/self/mountinfo").read_text().splitlines():
        before, after = line.split(" - ", 1)
        mount = before.split()[4]
        if mount.startswith(f"{root}/") and after.startswith("fuse"):
            mounts.append(mount)
    return mounts


@contextmanager
def trial_runtime(strategy, settings, logs):
    lazy = strategy == "lazy_loading"
    # A fresh daemon root isolates image blobs, unpacks and SOCI disk caches.
    with tempfile.TemporaryDirectory(prefix="cc-lab-", dir="/var/tmp") as directory:
        root = Path(directory)
        ctr_config = root / "containerd.toml"
        ctr_config.write_text(socket_config(root, lazy))
        nerdctl_config = write_nerdctl_config(root)
        soci = None
        with (logs / "containerd.log").open("wb") as ctr_log, (logs / "soci.log").open("wb") as soci_log:
            ctr = subprocess.Popen(["containerd", "--config", str(ctr_config)],
                                   stdout=ctr_log, stderr=ctr_log)
            nerdctl = [
                "env", f"NERDCTL_TOML={nerdctl_config}",
                "nerdctl", "--address", str(root / "ctr.sock"), "--namespace", "default",
                "--data-root", str(root / "nerdctl"), "--snapshotter", settings["snapshotter"],
            ]
            try:
                wait_socket(root / "ctr.sock", ctr)
                if lazy:
                    config = root / "soci.toml"
                    config.write_text(snapshotter_config(root, settings["background_fetch"]))
                    soci = subprocess.Popen([
                        "soci-snapshotter-grpc", "--config", str(config),
                        "--address", str(root / "soci.sock"), "--root", str(root / "soci"),
                        "--log-level", "info",
                    ], stdout=soci_log, stderr=soci_log)
                    wait_socket(root / "soci.sock", soci)
                yield nerdctl, root
            finally:
                try:
                    subprocess.run([*nerdctl, "rm", "-f", "cc-workload"],
                                   capture_output=True, timeout=15, check=False)
                finally:
                    if soci is not None:
                        stop(soci)
                    stop(ctr)
                    for mount in sorted(soci_mounts(root), key=len, reverse=True):
                        subprocess.run(["umount", "-l", mount], check=True)


def read_markers(command, stderr, deadline):
    markers = {}
    pending = b""
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=stderr) as process:
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ)
                while time.monotonic() < deadline:
                    if not selector.select(timeout=max(0, deadline - time.monotonic())):
                        break
                    data = process.stdout.raw.read(4096)
                    if not data:
                        break
                    lines = (pending + data).split(b"\n")
                    pending = lines.pop()
                    for line in lines:
                        ready = re.fullmatch(rb"READY (\d+)", line)
                        done = re.fullmatch(rb"DONE (\d+) (\d+) ([0-9a-f]{16})", line)
                        if ready and not markers:
                            markers["ready_ns"] = int(ready[1])
                        elif done and "ready_ns" in markers and "done_ns" not in markers:
                            markers.update(done_ns=int(done[1]), read_bytes=int(done[2]),
                                           checksum=done[3].decode())
            process.wait(timeout=max(0, deadline - time.monotonic()))
            if process.returncode or "done_ns" not in markers:
                raise RuntimeError(f"Workload failed or did not emit both markers (exit {process.returncode})")
            return markers
        finally:
            stop(process)


def measure(runtime, reference, state, trace, read_bytes, logs, timeout):
    nerdctl, root = runtime
    deadline = time.monotonic() + timeout
    started = time.monotonic_ns()
    mounts = []
    with (logs / f"{state}.log").open("wb") as log:
        if state == "cold":
            subprocess.run([*nerdctl, "pull", reference], stdout=log, stderr=log,
                           check=True, timeout=timeout)
            mounts = soci_mounts(root / "soci")
        markers = read_markers([
            *nerdctl, "run", "--rm", "--name", "cc-workload", "--net", "none",
            "--pull", "never", "--mount", f"type=bind,src={trace},dst=/trace,readonly",
            reference, "/payload.bin", "/trace", str(read_bytes),
        ], log, deadline)
    if not started <= markers["ready_ns"] <= markers["done_ns"] <= time.monotonic_ns():
        raise RuntimeError("Workload and runner markers do not share the expected guest clock")
    return {"start_ns": started, "fuse_mounts": len(mounts), **markers}
