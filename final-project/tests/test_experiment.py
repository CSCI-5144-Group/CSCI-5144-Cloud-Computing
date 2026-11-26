from contextlib import contextmanager, nullcontext
import hashlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import tomllib
import unittest
from unittest.mock import Mock, call, patch

from analysis.summary import paired_differences
from benchmark.workload import make_trace
from environment.network import REGISTRY_ADDRESS, calibrate, shape
from environment.registry import Registry, byte_range
from environment.runtime import read_markers, snapshotter_config, write_nerdctl_config
from images.build import blob_path, make_layout
from runner.config import identifier, load_profile
from runner.results import Results, read_records
from runner.run import (PairMeasurementError, calibrate_pending, observed_traffic,
                        run_campaign, run_pair, verify_cold)
from runner.schedule import build_schedule

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config/experiment.json"


class ExperimentTests(unittest.TestCase):
    def test_network_preflight_retains_outlying_measurements_at_fixed_settings(self):
        settings = {"rtt_tolerance_ms": 5, "min_bandwidth_ratio": 0.70}
        first = Mock(case={"bandwidth_mbps": 25, "rtt_ms": 30})
        second = Mock(case={"bandwidth_mbps": 100, "rtt_ms": 15})
        results = Mock()
        measured = [
            {"bandwidth_mbps": 23.9, "rtt_ms": 35.6,
             "rtt_samples_ms": [35.6] * 5, "ping_requests": 5},
            {"bandwidth_mbps": 45.7, "rtt_ms": None,
             "rtt_samples_ms": [], "ping_requests": 5},
        ]
        with (patch("runner.run.shape") as shape_link,
              patch("runner.run.time.sleep"),
              patch("runner.run.calibrate", side_effect=measured),
              patch("builtins.print")):
            calibrated = calibrate_pending("link", [first, first, second], settings, results)
        self.assertEqual(shape_link.call_args_list, [call("link", 25, 30), call("link", 100, 15)])
        self.assertEqual(calibrated, {
            (25, 30): {**measured[0], "configured_rtt_ms": 30,
                       "warnings": ["RTT differs from configured delay"]},
            (100, 15): {**measured[1], "configured_rtt_ms": 15,
                        "warnings": ["0/5 ping replies", "TCP throughput differs from configured rate"]},
        })
        self.assertEqual(results.record.call_count, 2)

    def test_preflight_still_stops_when_probe_cannot_connect(self):
        pending = [Mock(case={"bandwidth_mbps": 25, "rtt_ms": 30})]
        results = Mock()
        with (patch("runner.run.shape"), patch("runner.run.time.sleep"),
              patch("runner.run.calibrate", side_effect=RuntimeError("connection refused"))):
            with self.assertRaisesRegex(RuntimeError, "25 Mbps / 30 ms: connection refused"):
                calibrate_pending("link", pending, {}, results)
        self.assertEqual(results.record.call_args.kwargs["error"], "connection refused")

    def test_campaign_keeps_fixed_settings_and_continues_after_an_invalid_timing(self):
        settings = {"rtt_tolerance_ms": 5, "min_bandwidth_ratio": 0.70}
        pairs = [Mock(id=name, case={"bandwidth_mbps": 25, "rtt_ms": 30})
                 for name in ("timed-out", "completed")]
        results = Mock(path=Path("/tmp/run"))
        results.completed.return_value = set()
        measurement = {"bandwidth_mbps": 23.9, "rtt_ms": 35.6, "configured_rtt_ms": 30}
        with (patch("runner.run.system_metadata", return_value={"implementation_id": "current"}),
              patch("runner.run.registry_link", return_value=nullcontext("link")),
              patch("runner.run.calibrate_pending", return_value={(25, 30): measurement}),
              patch("runner.run.prewarm_registry"), patch("runner.run.shape") as shape_link,
              patch("runner.run.run_pair", side_effect=[PairMeasurementError("timeout"), None]) as execute,
              patch("builtins.print")):
            failures = run_campaign({"environment": settings}, pairs, "bundle", {}, results, "guest")
        self.assertEqual(failures, 1)
        shape_link.assert_called_once_with("link", 25, 30)
        self.assertEqual([entry.args[0].id for entry in execute.call_args_list], ["timed-out", "completed"])
        self.assertEqual(execute.call_args.args[-2], measurement)
        self.assertEqual(results.record.call_args.args[0], "pair_complete")

    def test_manifest_preserves_only_an_explicitly_compatible_previous_revision(self):
        config = load_profile(CONFIG, "pilot")
        with tempfile.TemporaryDirectory() as directory:
            results = Results(Path(directory), config)
            results.save_manifest({"implementation_id": "old", "kernel": "same"})
            path = results.path / "manifest.json"
            original = path.read_bytes()
            with self.assertRaisesRegex(ValueError, "Changed manifest fields: implementation_id"):
                results.save_manifest({"implementation_id": "new", "kernel": "same"})
            results.save_manifest({"implementation_id": "new", "kernel": "same"}, ("old",))
            self.assertEqual(path.read_bytes(), original)
            with self.assertRaisesRegex(ValueError, "Changed manifest fields: kernel"):
                results.save_manifest({"implementation_id": "new", "kernel": "changed"}, ("old",))

    def test_network_shaping_runs_on_transit_ports_in_both_directions(self):
        transit = ("ip", "netns", "exec", "cc-final-transit")
        with patch("environment.network.command") as command:
            shape((transit, "to-client", "to-registry"), 500, 90)
        self.assertEqual(command.call_args_list, [
            call(*transit, "tc", "qdisc", "replace", "dev", "to-registry", "root",
                 "netem", "limit", "16384", "delay", "45.0ms"),
            call(*transit, "tc", "qdisc", "replace", "dev", "to-client", "root",
                 "netem", "limit", "16384", "delay", "45.0ms", "rate", "500mbit"),
        ])

    def test_network_calibration_preserves_rtt_samples_and_uses_the_median(self):
        samples = [124.5, 90.4, 90.1, 90.0, 90.2]
        ping = Mock(returncode=0, stdout="\n".join(f"icmp_seq={index} time={value} ms"
                                     for index, value in enumerate(samples, 1)))
        iperf = Mock(stdout=json.dumps({
            "end": {"sum_received": {"bits_per_second": 480_000_000}},
        }))
        with patch("environment.network.command", side_effect=[ping, iperf]):
            measured = calibrate()
        self.assertEqual(measured, {
            "rtt_ms": 90.2, "rtt_samples_ms": samples, "ping_requests": 5, "bandwidth_mbps": 480.0,
        })

    def test_soci_mirror_has_an_explicit_http_scheme(self):
        config = tomllib.loads(snapshotter_config(Path("/tmp/cc-test"), False))
        self.assertEqual(config["resolver"]["host"][REGISTRY_ADDRESS]["mirrors"], [
            {"host": f"http://{REGISTRY_ADDRESS}", "insecure": True},
        ])

    def test_nerdctl_registry_config_uses_private_http_endpoint(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = tomllib.loads(write_nerdctl_config(root).read_text())
            self.assertEqual(config["hosts_dir"], [str(root / "registry-hosts")])
            hosts = Path(config["hosts_dir"][0]) / REGISTRY_ADDRESS / "hosts.toml"
            endpoint = f"http://{REGISTRY_ADDRESS}"
            self.assertEqual(tomllib.loads(hosts.read_text()), {
                "server": endpoint,
                "host": {endpoint: {"capabilities": ["pull", "resolve"]}},
            })

    def test_profiles_and_paired_schedule(self):
        for name, count in (("pilot", 9), ("main", 144)):
            config = load_profile(CONFIG, name)
            schedule = build_schedule(config)
            self.assertEqual(len(schedule), count)
            self.assertEqual(schedule, build_schedule(config))
            self.assertEqual(len({pair.id for pair in schedule}), count)
        orders = {}
        for pair in schedule:
            previous = orders.get(identifier(pair.case))
            if previous:
                self.assertEqual(previous[::-1], pair.strategies)
            orders[identifier(pair.case)] = pair.strategies

    def test_duplicate_conditions_rejected(self):
        config = json.loads(CONFIG.read_text())
        config["profiles"]["pilot"]["extra_cases"][0].update(
            access_density_pct=80, access_pattern="random_scattered")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "duplicate.json"
            path.write_text(json.dumps(config))
            with self.assertRaisesRegex(ValueError, "duplicate"):
                load_profile(path, "pilot")

    @unittest.skipUnless(shutil.which("cc"), "requires C compiler")
    def test_real_reader_with_repeatable_trace(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            reader, payload, trace = (root / name for name in ("reader", "payload", "trace"))
            subprocess.run(["cc", "-std=c17", "-Wall", "-Wextra", "-Werror", "-O2",
                            str(ROOT / "benchmark/read_payload.c"), "-o", str(reader)], check=True)
            payload.write_bytes(bytes(range(256)) * 4096)
            case = {"payload_size_mib": 1, "access_density_pct": 40,
                    "access_pattern": "random_scattered"}
            expected = make_trace(case, 64, 23, trace)
            contents = trace.read_bytes()
            make_trace(case, 64, 23, trace)
            self.assertEqual(contents, trace.read_bytes())
            offsets = [int.from_bytes(contents[i:i + 8], "little")
                       for i in range(0, len(contents), 8)]
            self.assertEqual(len(offsets), len(set(offsets)))
            command = [str(reader), str(payload), str(trace), str(64 * 1024)]
            first = read_markers(command, subprocess.DEVNULL, time.monotonic() + 5)
            second = read_markers(command, subprocess.DEVNULL, time.monotonic() + 5)
            self.assertEqual(first["read_bytes"], expected["read_bytes"])
            self.assertEqual(first["checksum"], second["checksum"])
            self.assertGreaterEqual(first["done_ns"], first["ready_ns"])

    def test_http_registry_serves_image_and_byte_ranges(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            reader, payload = root / "reader", root / "payload"
            reader.write_bytes(b"reader")
            payload.write_bytes(b"payload")
            layout = root / "bundle"
            manifest, layers = make_layout(layout, reader, payload, "arm64")
            (layout / "catalog.json").write_text(json.dumps({"images": {"64": {
                "full_pull": manifest, "manifests": {manifest["digest"]: manifest["mediaType"]}
            }}}))
            events = root / "events.jsonl"
            # Exercise HTTP parsing and responses without depending on loopback sandbox access.
            class Connection:
                def __init__(self, request):
                    self.request = request.encode()
                    self.response = bytearray()

                def makefile(self, *_args):
                    return io.BytesIO(self.request)

                def sendall(self, data):
                    self.response.extend(data)

            with Registry(("127.0.0.1", 0), layout, events, bind_and_activate=False) as registry:
                def request(method, target, extra=""):
                    connection = Connection(
                        f"{method} {target} HTTP/1.1\r\nHost: localhost\r\n"
                        f"Connection: close\r\n{extra}\r\n")
                    registry.RequestHandlerClass(connection, ("127.0.0.1", 0), registry)
                    return bytes(connection.response).split(b"\r\n\r\n", 1)

                headers, body = request("GET", "/v2/payload-64/manifests/full-pull")
                self.assertIn(b"200 OK", headers)
                self.assertIn(manifest["digest"].encode(), headers)
                self.assertEqual(hashlib.sha256(body).hexdigest(), manifest["digest"].split(":")[1])
                digest = layers[-1]["digest"]
                route = f"/v2/payload-64/blobs/{digest}"
                headers, body = request("GET", route, "Range: bytes=7-38\r\n")
                self.assertIn(b"206 Partial Content", headers)
                self.assertEqual(body, blob_path(layout, digest).read_bytes()[7:39])
                headers, body = request("HEAD", route)
                self.assertIn(f"Content-Length: {layers[-1]['size']}".encode(), headers)
                self.assertEqual(body, b"")
                headers, body = request("GET", route, "Range: bytes=999999-\r\n")
                self.assertIn(b"416", headers)
                self.assertEqual(body, b"")
            self.assertEqual([row["bytes"] for row in read_records(events)][1:], [32, 0, 0])
            self.assertEqual(byte_range("bytes=-5", 50), (45, 49))

    def test_traffic_checks_require_cold_mode_evidence(self):
        measure = {"start_ns": 10, "ready_ns": 20, "done_ns": 40, "fuse_mounts": 1}
        payload = {"digest": "test", "size": 32}
        event = {"start_ns": 25, "digest": "test", "status": 206, "method": "GET", "bytes": 32}
        traffic = observed_traffic([event], measure, payload)
        self.assertIsNone(verify_cold("lazy_loading", measure, traffic, payload))
        self.assertIsNotNone(verify_cold("full_pull", measure, traffic, payload))
        self.assertIsNotNone(verify_cold("lazy_loading", {**measure, "fuse_mounts": 0}, traffic, payload))

    def test_pair_keeps_state_and_reuses_trace(self):
        config = load_profile(CONFIG, "pilot")
        pair = build_schedule(config)[0]
        payload = {"digest": "sha256:sample", "size": 32}
        catalog = {"images": {str(pair.case["payload_size_mib"]): {"layers": [payload]}}}
        order = []
        traces = set()
        active = set()

        @contextmanager
        def runtime(strategy, _settings, _logs):
            self.assertFalse(active)
            active.add(strategy)
            try:
                yield strategy
            finally:
                active.remove(strategy)

        def measure(strategy, _ref, state, trace, block_size, _logs, _timeout):
            order.append((strategy, state))
            traces.add(trace.read_bytes())
            started = len(order) * 100
            lazy = strategy == "lazy_loading"
            if state == "cold":
                event = {"start_ns": started + 1, "digest": payload["digest"],
                         "status": 206 if lazy else 200, "method": "GET", "bytes": 32}
                with events.open("a") as stream:
                    stream.write(json.dumps(event) + "\n")
            return {"start_ns": started, "ready_ns": started + 10, "done_ns": started + 20,
                    "read_bytes": trace.stat().st_size // 8 * block_size,
                    "checksum": "sample", "fuse_mounts": int(lazy and state == "cold")}

        with tempfile.TemporaryDirectory() as directory:
            store = Results(Path(directory), config)
            events = store.path / "registry-requests.jsonl"
            events.touch()
            with patch("runner.run.trial_runtime", runtime), patch("runner.run.measure", measure):
                run_pair(pair, "attempt", config, catalog, store, {}, events)
            records = list(read_records(store.trial_file))
        self.assertEqual(order, [(strategy, state) for strategy in pair.strategies
                                 for state in ("cold", "warm_restart")])
        self.assertEqual(len(traces), 1)
        self.assertEqual([row["event"] for row in records].count("trial"), 4)
        self.assertEqual([row["event"] for row in records].count("sequence_complete"), 2)

    def test_resume_keeps_only_committed_attempt_in_summary(self):
        config = load_profile(CONFIG, "pilot")
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            store = Results(base, config)
            pair = build_schedule(config)[0]
            for attempt, start in (("failed", 99), ("good", 10)):
                for strategy, extra in (("full_pull", 20), ("lazy_loading", 0)):
                    store.record("trial", pair_id=pair.id, attempt=attempt, start_state="cold",
                                 strategy=strategy, case=pair.case, block=pair.block, valid=True,
                                 total_ms=start + extra, startup_ms=start,
                                 traffic={"payload": {"response_bytes": 0}})
            store.record("pair_complete", pair_id=pair.id, attempt="good")
            with store.trial_file.open("ab") as stream:
                stream.write(b'{"event":')
            resumed = Results(base, config, store.path)
            with resumed.lock():
                self.assertEqual(resumed.completed(), {pair.id})
                resumed.record("test")
            rows = list(paired_differences(read_records(resumed.trial_file)))
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["delta_total_ms"], 20)
            self.assertEqual(rows[0]["full_total_ms"], 30)


if __name__ == "__main__":
    unittest.main()
