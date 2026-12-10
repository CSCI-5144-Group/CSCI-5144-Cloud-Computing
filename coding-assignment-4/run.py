#!/usr/bin/env python3
"""Build, start three nodes, sweep concurrency, and retain all trial results."""
import argparse
import csv
import datetime
import io
import json
import os
import platform
from pathlib import Path
import statistics
import subprocess
import sys
import time
import urllib.request

ROOT = Path(__file__).resolve().parent


def wait_ready(addresses, processes):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    deadline = time.monotonic() + 15
    for node, address in enumerate(addresses):
        while True:
            if any(p.poll() is not None for p in processes):
                raise RuntimeError("A server exited; check node logs in the results directory.")
            try:
                with opener.open(f"http://{address}/_health", timeout=0.5) as response:
                    if json.load(response) == {"node": node, "status": "ok"}:
                        break
                raise RuntimeError(f"Unexpected node identity at {address}")
            except OSError:
                if time.monotonic() >= deadline:
                    raise RuntimeError(f"Node {node} did not become ready at {address}")
                time.sleep(0.1)


def summarize(rows, expected_trials, path, in_memory):
    groups = {}
    for row in rows:
        groups.setdefault((int(row["connections"]), int(row["client_threads"])), []).append(row)
    lines = [
        "# Benchmark sweep",
        "",
        "**IN-PROCESS HTTP TEST ONLY — not a network or leaderboard score.**"
        if in_memory else "Transport: TCP HTTP/1.1 (three independent processes or externally supplied nodes).",
        "",
        "| Connections | Client threads | Valid / trials | Median ops/s | Median mean latency (ms) | Max error rate |",
        "|---:|---:|---:|---:|---:|---:|",
    ]
    candidates = []
    for (workers, threads), group in sorted(groups.items()):
        valid = [r for r in group if r["valid"] == "true"]
        err = max(float(r["error_rate_pct"]) for r in group)
        if valid:
            throughput = statistics.median(float(r["throughput_ops_s"]) for r in valid)
            latency = statistics.median(float(r["mean_latency_ms"]) for r in valid)
            lines.append(f"| {workers} | {threads} | {len(valid)}/{expected_trials} | {throughput:,.0f} | {latency:.4f} | {err:.4f}% |")
            if len(valid) == expected_trials:
                candidates.append((workers, threads, throughput, latency))
        else:
            lines.append(f"| {workers} | {threads} | 0/{expected_trials} | — | — | {err:.4f}% |")
    if candidates:
        best = max(candidates, key=lambda c: c[2])
        fastest = min(candidates, key=lambda c: c[3])
        lines += ["", f"Highest median throughput: {best[2]:,.0f} ops/s, {best[0]} connections, {best[1]} client threads; mean latency {best[3]:.4f} ms.",
                  f"Lowest median mean latency: {fastest[3]:.4f} ms, {fastest[0]} connections, {fastest[1]} client threads; throughput {fastest[2]:,.0f} ops/s."]
        front = [p for p in candidates if not any(q[2] >= p[2] and q[3] <= p[3] and (q[2] > p[2] or q[3] < p[3]) for q in candidates)]
        lines += ["", "Pareto-efficient settings (no other fully valid setting has both higher throughput and lower latency):",
                  *(f"- {p[0]} connections / {p[1]} client threads: {p[2]:,.0f} ops/s, {p[3]:.4f} ms" for p in sorted(front))]
    else:
        lines += ["", "No complete zero-error configuration was measured."]
    path.write_text("\n".join(lines) + "\n")


def publish_results(output, metadata, rows, destination):
    """Publish only a completed live TCP sweep; never replace it with diagnostics."""
    summary = (output / "summary.md").read_text().splitlines()
    rel = os.path.relpath(output, destination.parent)
    deployment = "External three-node deployment" if metadata["external"] else "Three native server processes"
    lines = [
        "# Benchmark Results",
        "",
        "**Completed live TCP benchmark.**",
        "",
        f"- Deployment: {deployment}",
        f"- Client host: {metadata['host']}",
        f"- Server runtime threads per node: {metadata['server_threads']} (configured/reported)",
        f"- Workload: {metadata['mode']}, {metadata['keys']:,} keys, {metadata['bytes']} bytes/value",
        f"- Trials: {metadata['trials']} per configuration; {metadata['warmup']:g}s warm-up, {metadata['seconds']:g}s measured",
        f"- Total successful operations: {sum(int(r['successful']) for r in rows):,}",
        f"- Total errors: {sum(int(r['errors']) for r in rows):,}",
        "",
        *summary[2:],
        "",
        f"Raw data: [Trials CSV]({rel}/trials.csv) · [Configuration]({rel}/config.json)",
        "",
        "Functional verification: [VERIFICATION.md](VERIFICATION.md).",
    ]
    destination.write_text("\n".join(lines) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers", nargs="+", type=int, default=[3, 6, 12, 24, 48, 96, 192])
    parser.add_argument("--client-threads", nargs="+", type=int, default=[3])
    parser.add_argument("--server-threads", type=int, default=2)
    parser.add_argument("--keys", type=int, default=30000)
    parser.add_argument("--bytes", type=int, default=128)
    parser.add_argument("--seconds", type=float, default=10)
    parser.add_argument("--warmup", type=float, default=2)
    parser.add_argument("--trials", type=int, default=3)
    parser.add_argument("--mode", choices=["mixed", "set", "get"], default="mixed")
    parser.add_argument("--nodes", default="127.0.0.1:18081,127.0.0.1:18082,127.0.0.1:18083")
    parser.add_argument("--external", action="store_true", help="Use already-running nodes, e.g. Docker Compose")
    parser.add_argument("--in-memory-test", action="store_true", help="Test only; never a leaderboard score")
    parser.add_argument("--offline", action="store_true", help="Build using cached Cargo dependencies")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--no-publish", action="store_true", help="Keep RESULTS.md unchanged (e.g. for smoke tests)")
    args = parser.parse_args()
    if args.trials < 1 or args.server_threads < 1 or any(w < 3 or w % 3 for w in args.workers) or any(t < 1 for t in args.client_threads):
        parser.error("positive trial/thread counts and workers divisible by 3 required")
    if args.external and args.in_memory_test:
        parser.error("--external and --in-memory-test are incompatible")
    addresses = args.nodes.split(",")
    if len(addresses) != 3 or len(set(addresses)) != 3:
        parser.error("provide exactly three distinct IP:PORT addresses")
    build = ["cargo", "build", "--locked", "--release"]
    if args.offline:
        build.append("--offline")
    subprocess.run(build, cwd=ROOT, check=True)
    target = Path(os.environ.get("CARGO_TARGET_DIR", ROOT / "target"))
    if not target.is_absolute():
        target = ROOT / target
    binary = target / "release"
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d-%H%M%S-%fZ")
    output = args.output or ROOT / "results" / stamp
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    metadata = vars(args).copy()
    metadata.update(host=platform.platform(), cpu_count=os.cpu_count(), timestamp_utc=stamp,
                    rustc=subprocess.check_output(["rustc", "--version"], text=True).strip())
    (output / "config.json").write_text(json.dumps(metadata, default=str, indent=2) + "\n")
    processes, files, rows = [], [], []
    failed = False
    try:
        if not args.in_memory_test:
            if not args.external:
                for n, address in enumerate(addresses):
                    f = (output / f"node{n}.log").open("w")
                    files.append(f)
                    processes.append(subprocess.Popen([str(binary / "server"), str(n), address, str(args.server_threads)],
                                                      stdout=f, stderr=f, cwd=ROOT))
            wait_ready(addresses, processes)
        with (output / "trials.csv").open("w", newline="") as file:
            writer = None
            for threads in dict.fromkeys(args.client_threads):
                for workers in dict.fromkeys(args.workers):
                    for trial in range(1, args.trials + 1):
                        print(f"Trial {trial}/{args.trials}: {workers} connections, {threads} client threads", flush=True)
                        cmd = [str(binary / "benchmark"), "--nodes", args.nodes, "--workers", str(workers),
                               "--threads", str(threads), "--keys", str(args.keys), "--bytes", str(args.bytes),
                               "--seconds", str(args.seconds), "--warmup", str(args.warmup), "--mode", args.mode]
                        if args.in_memory_test:
                            cmd.append("--in-memory-test")
                        proc = subprocess.run(cmd, capture_output=True, text=True)
                        print(proc.stderr, end="", file=sys.stderr)
                        (output / f"w{workers}-t{threads}-trial{trial}.txt").write_text(proc.stderr + "\n" + proc.stdout)
                        parsed = list(csv.DictReader(io.StringIO(proc.stdout)))
                        if len(parsed) != 1:
                            raise RuntimeError("Benchmark did not produce a measured trial; check trial log.")
                        row = parsed[0]
                        row.update(trial=str(trial), valid=str(proc.returncode == 0).lower())
                        if writer is None:
                            writer = csv.DictWriter(file, fieldnames=list(row))
                            writer.writeheader()
                        writer.writerow(row)
                        file.flush()
                        rows.append(row)
                        print(f"{row['throughput_ops_s']} ops/s, {row['mean_latency_ms']} ms, {row['error_rate_pct']}% errors", flush=True)
                        if proc.returncode:
                            failed = True
                            raise RuntimeError("Invalid trial; stopped rather than reporting an incomplete sweep as success.")
    except (RuntimeError, OSError, KeyboardInterrupt) as exc:
        failed = True
        print(str(exc), file=sys.stderr)
        (output / "failure.txt").write_text(str(exc) + "\n")
    finally:
        for p in processes:
            if p.poll() is None:
                p.terminate()
        for p in processes:
            try:
                p.wait(timeout=3)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
        for f in files:
            f.close()
        summarize(rows, args.trials, output / "summary.md", args.in_memory_test)
        if not failed and not args.in_memory_test and not args.no_publish:
            expected = len(set(args.workers)) * len(set(args.client_threads)) * args.trials
            if len(rows) == expected and all(r["valid"] == "true" and int(r["errors"]) == 0 for r in rows):
                publish_results(output, metadata, rows, ROOT / "RESULTS.md")
                print(f"Summary: {ROOT / 'RESULTS.md'}")
        print(f"Results: {output}")
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
