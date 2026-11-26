"""Shape the private registry link and calibrate the resulting RTT and TCP rate."""
from contextlib import contextmanager
import json
import os
import re
from statistics import median
import subprocess
import sys
import time
from urllib.request import ProxyHandler, build_opener

REGISTRY_IP = "198.18.44.2"
CLIENT_IP = "198.18.44.1"
REGISTRY_PORT = 5000
REGISTRY_ADDRESS = f"{REGISTRY_IP}:{REGISTRY_PORT}"


def command(*args, check=True, **kwargs):
    return subprocess.run(args, check=check, text=True, **kwargs)


def stop(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=8)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


@contextmanager
def registry_link(bundle, output):
    suffix = format(os.getpid(), "x")
    # A single named namespace also prevents concurrent campaigns in the same guest.
    namespace, client, server = "cc-final-registry", f"cclc{suffix}", f"ccls{suffix}"
    transit = "cc-final-transit"
    to_client, to_registry = "to-client", "to-registry"
    bridge = "cc-bridge"
    processes = []
    if command("ip", "route", "show", "exact", "198.18.44.0/30", capture_output=True).stdout.strip():
        raise RuntimeError("The benchmark subnet 198.18.44.0/30 is already in use")
    command("ip", "netns", "add", namespace)
    namespaces = [namespace]
    try:
        command("ip", "netns", "add", transit)
        namespaces.append(transit)
        prefix = ("ip", "netns", "exec", namespace)
        transit_prefix = ("ip", "netns", "exec", transit)
        command("ip", "link", "add", client, "type", "veth", "peer",
                "name", to_client, "netns", transit)
        command(*prefix, "ip", "link", "add", server, "type", "veth", "peer",
                "name", to_registry, "netns", transit)
        # Delay packets on the bridge ports immediately before receiver ingress.
        # This keeps the delay queue off each TCP sender's own interface.
        command(*transit_prefix, "ip", "link", "add", bridge, "type", "bridge")
        for port in (to_client, to_registry):
            command(*transit_prefix, "ip", "link", "set", port, "master", bridge)
            command(*transit_prefix, "ip", "link", "set", port, "up")
        command(*transit_prefix, "ip", "link", "set", bridge, "up")
        command("ip", "addr", "add", f"{CLIENT_IP}/30", "dev", client)
        command(*prefix, "ip", "addr", "add", f"{REGISTRY_IP}/30", "dev", server)
        command("ip", "link", "set", client, "up")
        command(*prefix, "ip", "link", "set", server, "up")
        command(*prefix, "ip", "link", "set", "lo", "up")
        command("ethtool", "-K", client, "tso", "off", "gso", "off", "gro", "off")
        command(*prefix, "ethtool", "-K", server, "tso", "off", "gso", "off", "gro", "off")
        with (output / "registry.log").open("a") as log:
            processes.append(subprocess.Popen([
                *prefix, sys.executable, "-m", "environment.registry", str(bundle),
                str(output / "registry-requests.jsonl"), "--bind", REGISTRY_IP,
                "--port", str(REGISTRY_PORT),
            ], stdout=log, stderr=log))
            processes.append(subprocess.Popen([
                *prefix, "iperf3", "-s", "-B", REGISTRY_IP,
            ], stdout=log, stderr=log))
            opener = build_opener(ProxyHandler({}))
            for _ in range(50):
                if any(process.poll() is not None for process in processes):
                    raise RuntimeError("Registry or iperf3 exited. See registry.log.")
                try:
                    with opener.open(f"http://{REGISTRY_ADDRESS}/v2/", timeout=1):
                        break
                except OSError:
                    time.sleep(0.1)
            else:
                raise RuntimeError("Registry did not become ready. See registry.log.")
            yield transit_prefix, to_client, to_registry
    finally:
        for process in reversed(processes):
            stop(process)
        subprocess.run(["ip", "link", "delete", client], capture_output=True)
        for created in reversed(namespaces):
            subprocess.run(["ip", "netns", "delete", created], check=True)


def shape(link, bandwidth_mbps, rtt_ms):
    prefix, to_client, to_registry = link
    one_way = f"{rtt_ms / 2}ms"
    command(*prefix, "tc", "qdisc", "replace", "dev", to_registry, "root", "netem",
            "limit", "16384", "delay", one_way)
    command(*prefix, "tc", "qdisc", "replace", "dev", to_client, "root", "netem",
            "limit", "16384", "delay", one_way, "rate", f"{bandwidth_mbps}mbit")


def calibrate():
    ping = command("ping", "-c", "5", "-i", "0.2", "-w", "8", REGISTRY_IP,
                   check=False, capture_output=True, env={**os.environ, "LC_ALL": "C"})
    if ping.returncode not in (0, 1):
        raise RuntimeError(f"Registry ping could not be run: {ping.stderr.strip()}")
    samples = [float(value) for value in re.findall(r"time[=<]([\d.]+) ms", ping.stdout)]
    # Reverse TCP mode exercises the shaped registry-to-client direction.
    output = command("iperf3", "-c", REGISTRY_IP, "-R", "-J", "-t", "10", "-O", "3",
                     capture_output=True, timeout=30).stdout
    throughput = json.loads(output)["end"]["sum_received"]["bits_per_second"] / 1_000_000
    return {"rtt_ms": median(samples) if samples else None, "rtt_samples_ms": samples,
            "ping_requests": 5, "bandwidth_mbps": throughput}
