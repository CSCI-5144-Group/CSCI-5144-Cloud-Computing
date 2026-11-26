"""Execute and validate paired Full Pull and SOCI trials."""
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import time
import uuid

from benchmark.workload import make_trace
from environment.network import REGISTRY_ADDRESS, calibrate, registry_link, shape
from environment.runtime import measure, trial_runtime
from images.build import build_inputs, native_architecture

from .config import identifier

PROJECT_ROOT = Path(__file__).resolve().parents[1]
# These files changed when network measurements moved to untimed preflight.
# Substitute their previous hashes and verify every remaining file as it is.
PRE_PREFLIGHT_FILE_HASHES = {
    "environment/network.py": "8e6a63618efb76345b4471cd4e9fb85a01ed5af91e8aa7d8884907804dcfaa23",
    "runner/__main__.py": "8c003d8300a7f925c157d48786542a7f6f2a6e6bb641766a1a65ba8c83ad30b4",
    "runner/results.py": "8fc045c567a65160b5ecdf083925f9ae87235bd19d2f2abcc86ba4f540ea7ee6",
    "runner/run.py": "59d1978d0e3ae6ee96ce28e96844e38e218c5c68e411dcbb38e7e27277b4b695",
}


class PairMeasurementError(RuntimeError):
    """A recorded trial outcome makes this pair unusable for paired timings."""


def preflight(bundle, config):
    if platform.system() != "Linux" or os.geteuid() != 0:
        raise RuntimeError("Run measured trials as root inside the dedicated Linux VM")
    required = ("containerd", "nerdctl", "soci-snapshotter-grpc", "runc",
                "ip", "tc", "ping", "iperf3", "ethtool", "umount")
    missing = [entry for entry in required if shutil.which(entry) is None]
    if missing or not Path("/dev/fuse").exists():
        raise RuntimeError("Missing Linux dependencies: " + ", ".join(
            missing + ([] if Path("/dev/fuse").exists() else ["/dev/fuse"])))
    catalog = json.loads((bundle / "catalog.json").read_text())
    if catalog["build_id"] != identifier(build_inputs(config, native_architecture())):
        raise ValueError("Image catalog does not match the current config, architecture or reader source")
    sizes = {str(case["payload_size_mib"]) for case in config["cases"]}
    if not sizes <= catalog["images"].keys():
        raise ValueError(f"Image catalog lacks payload sizes: {sorted(sizes - catalog['images'].keys())}")
    return catalog


def implementation_file_hashes():
    return {
        str(path.relative_to(PROJECT_ROOT)): hashlib.sha256(path.read_bytes()).hexdigest()
        for directory in ("runner", "environment", "benchmark", "images")
        for path in sorted((PROJECT_ROOT / directory).glob("*.py"))
    }


def preflight_predecessor_id():
    return identifier({**implementation_file_hashes(), **PRE_PREFLIGHT_FILE_HASHES})


def system_metadata(catalog, host_label):
    versions = {
        tool: subprocess.check_output([tool, flag], text=True,
                                      stderr=subprocess.STDOUT).strip()
        for tool, flag in (("containerd", "--version"), ("nerdctl", "--version"),
                           ("soci-snapshotter-grpc", "--version"), ("runc", "--version"),
                           ("ip", "-V"), ("tc", "-V"), ("iperf3", "--version"))
    }
    meminfo = Path("/proc/meminfo").read_text().splitlines()[0]
    cpuinfo = Path("/proc/cpuinfo").read_text().split("\n\n")[0]
    return {"catalog": catalog, "tool_versions": versions, "kernel": platform.release(),
            "architecture": platform.machine(), "python": sys.version, "hostname": platform.node(),
            "host_label": host_label, "guest_cpuinfo": cpuinfo,
            "guest_vcpus": os.cpu_count(), "guest_meminfo": meminfo,
            "implementation_id": identifier(implementation_file_hashes()),
            "reset": "fresh_daemon_stores", "storage_filesystem": subprocess.check_output(
                ["stat", "-f", "-c", "%T", "/var/tmp"], text=True).strip()}


def prewarm_registry(bundle):
    # Prewarm only registry backing data. Client state lives in new files per sequence.
    for path in sorted((bundle / "blobs" / "sha256").iterdir()):
        with path.open("rb") as stream:
            while stream.read(1024 * 1024):
                pass


def traffic_totals(events):
    return {
        "requests": len(events),
        "range_responses": sum(event["status"] == 206 and event["method"] == "GET" for event in events),
        "response_bytes": sum(event["bytes"] for event in events),
        "status_counts": dict(Counter(event["status"] for event in events)),
    }


def observed_traffic(events, measurement, payload):
    # Assign request-level bytes to the phase where the request started.
    selected = [event for event in events
                if measurement["start_ns"] <= event["start_ns"] < measurement["done_ns"]]
    before = [event for event in selected if event["start_ns"] < measurement["ready_ns"]]
    after = [event for event in selected if event["start_ns"] >= measurement["ready_ns"]]
    payload_events = [event for event in selected if event["digest"] == payload["digest"]]
    return {"startup": traffic_totals(before), "workload": traffic_totals(after),
            "payload": traffic_totals(payload_events),
            "payload_startup": traffic_totals(
                [event for event in payload_events if event["start_ns"] < measurement["ready_ns"]])}


def verify_cold(strategy, measurement, traffic, payload):
    if strategy == "lazy_loading":
        if not measurement["fuse_mounts"] or not traffic["payload"]["range_responses"]:
            return "Cold SOCI path lacked a FUSE mount or a payload range response"
    elif traffic["payload_startup"]["response_bytes"] < payload["size"]:
        return "Cold Full Pull did not fetch the complete payload layer"
    return None


def run_pair(pair, attempt, config, catalog, results, calibration, events_path):
    case = pair.case
    attempt_dir = results.path / "pairs" / pair.id / attempt
    attempt_dir.mkdir(parents=True)
    trace = attempt_dir / "trace.bin"
    read_kib = config["workload"]["read_size_kib"]
    workload = make_trace(case, read_kib, pair.trace_seed, trace)
    trace_digest = hashlib.sha256(trace.read_bytes()).hexdigest()
    image = catalog["images"][str(case["payload_size_mib"])]
    payload = image["layers"][-1]
    checksums = []
    for strategy in pair.strategies:
        logs = attempt_dir / strategy
        logs.mkdir()
        tag = strategy.replace("_", "-")
        reference = f"{REGISTRY_ADDRESS}/payload-{case['payload_size_mib']}:{tag}"
        settings = config["strategies"][strategy]
        offset = events_path.stat().st_size
        sequence_start = time.monotonic_ns()
        with trial_runtime(strategy, settings, logs) as runtime:
            for state in config["protocol"]["start_sequence"]:
                try:
                    measurement = measure(runtime, reference, state, trace, read_kib * 1024,
                                          logs, config["protocol"]["trial_timeout_s"])
                except subprocess.TimeoutExpired as error:
                    raise PairMeasurementError(
                        f"{strategy} {state} timed out after {config['protocol']['trial_timeout_s']} s"
                    ) from error
                with events_path.open("r") as stream:
                    stream.seek(offset)
                    events = [json.loads(line) for line in stream if line.endswith("\n")]
                traffic = observed_traffic(events, measurement, payload)
                error = None
                if measurement["read_bytes"] != workload["read_bytes"]:
                    error = "Workload read an unexpected number of bytes"
                elif state == "cold":
                    error = verify_cold(strategy, measurement, traffic, payload)
                checksums.append(measurement["checksum"])
                results.record(
                    "trial", pair_id=pair.id, attempt=attempt, block=pair.block, case=case,
                    strategy=strategy, start_state=state, trace_seed=pair.trace_seed,
                    trace_sha256=trace_digest, realized_density_pct=workload["realized_density_pct"],
                    payload_layer=payload, network=calibration, timestamps=measurement,
                    traffic=traffic, valid=error is None, error=error,
                    startup_ms=(measurement["ready_ns"] - measurement["start_ns"]) / 1e6,
                    workload_ms=(measurement["done_ns"] - measurement["ready_ns"]) / 1e6,
                    total_ms=(measurement["done_ns"] - measurement["start_ns"]) / 1e6,
                )
                if measurement["read_bytes"] != workload["read_bytes"]:
                    raise RuntimeError(error)
                if error:
                    raise PairMeasurementError(error)
        results.record("sequence_complete", pair_id=pair.id, attempt=attempt, strategy=strategy,
                       elapsed_ms=(time.monotonic_ns() - sequence_start) / 1e6)
    if len(set(checksums)) != 1:
        raise RuntimeError("Benchmark checksums differ across the paired trials")


def calibrate_pending(link, pending, settings, results):
    networks = dict.fromkeys(
        (pair.case["bandwidth_mbps"], pair.case["rtt_ms"]) for pair in pending
    )
    calibrated = {}
    for bandwidth, rtt in networks:
        shape(link, bandwidth, rtt)
        time.sleep(1)
        try:
            measured = calibrate()
        except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as error:
            results.record("network_calibration", target_bandwidth_mbps=bandwidth,
                           target_rtt_ms=rtt, configured_rtt_ms=rtt, error=str(error))
            raise RuntimeError(f"Network probe failed at {bandwidth} Mbps / {rtt} ms: {error}") from error
        warnings = []
        observed_rtt = measured["rtt_ms"]
        replies = len(measured["rtt_samples_ms"])
        if replies < measured["ping_requests"]:
            warnings.append(f"{replies}/{measured['ping_requests']} ping replies")
        if observed_rtt is not None and abs(observed_rtt - rtt) > settings["rtt_tolerance_ms"]:
            warnings.append("RTT differs from configured delay")
        if not (bandwidth * settings["min_bandwidth_ratio"]
                <= measured["bandwidth_mbps"] <= bandwidth * 1.10):
            warnings.append("TCP throughput differs from configured rate")
        results.record("network_calibration", target_bandwidth_mbps=bandwidth,
                       target_rtt_ms=rtt, configured_rtt_ms=rtt, measured=measured,
                       warnings=warnings)
        rtt_label = "RTT unavailable" if observed_rtt is None else f"{observed_rtt:.1f} ms"
        status = ", ".join(warnings) or "observed"
        print(f"Network {bandwidth} Mbps / {rtt} ms: "
              f"{measured['bandwidth_mbps']:.1f} Mbps / {rtt_label} ({status})", flush=True)
        calibrated[(bandwidth, rtt)] = {**measured, "configured_rtt_ms": rtt, "warnings": warnings}
    return calibrated


def run_campaign(config, schedule, bundle, catalog, results, host_label):
    metadata = system_metadata(catalog, host_label)
    results.save_manifest(metadata, (preflight_predecessor_id(),))
    results.record("session_start", planned_pair_ids=[pair.id for pair in schedule],
                   implementation_id=metadata["implementation_id"])
    completed = results.completed()
    pending = [pair for pair in schedule if pair.id not in completed]
    if not pending:
        print("All selected pairs already completed.")
        return 0
    active_network = None
    failures = 0
    with registry_link(bundle, results.path) as link:
        calibrated = calibrate_pending(link, pending, config["environment"], results)
        prewarm_registry(bundle)
        for index, pair in enumerate(pending, 1):
            bandwidth, rtt = pair.case["bandwidth_mbps"], pair.case["rtt_ms"]
            network = (bandwidth, rtt)
            attempt = uuid.uuid4().hex[:12]
            print(f"[{index}/{len(pending)}] {pair.id} {pair.case} {pair.strategies}", flush=True)
            results.record("pair_start", pair_id=pair.id, attempt=attempt, block=pair.block,
                           case=pair.case, strategy_order=pair.strategies)
            try:
                if network != active_network:
                    shape(link, bandwidth, rtt)
                    active_network = network
                run_pair(pair, attempt, config, catalog, results, calibrated[network],
                         results.path / "registry-requests.jsonl")
            except PairMeasurementError as error:
                results.record("pair_failed", pair_id=pair.id, attempt=attempt, error=str(error))
                print(f"Pair {pair.id} has no valid timing comparison: {error}. Continuing.",
                      file=sys.stderr, flush=True)
                failures += 1
            except (RuntimeError, OSError, subprocess.SubprocessError, ValueError) as error:
                results.record("pair_failed", pair_id=pair.id, attempt=attempt, error=str(error))
                print(f"Pair {pair.id} failed: {error}", file=sys.stderr, flush=True)
                failures += 1
                print("Resume this run after checking the logs.", file=sys.stderr)
                break
            else:
                results.record("pair_complete", pair_id=pair.id, attempt=attempt)
                completed.add(pair.id)
    return failures
