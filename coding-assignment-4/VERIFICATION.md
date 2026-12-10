# Verification report

## Build and functionality

- Release build: PASS (Rust 1.86.0 on Apple Silicon macOS).
- Cargo tests: PASS (4/4): hash distribution, independent shards and API
  validation, HTTP keep-alive, concurrent same-key writes.
- Clippy with warnings treated as errors: PASS.
- Docker Compose configuration parsing: PASS; the submitted measurements
  use native processes, not Docker.

## Live TCP benchmark

The submitted run uses three independent server processes communicating
over TCP HTTP/1.1 on localhost. Each server owns its assigned keys.
The client checks the three node identities, seeds keys, runs a warm-up,
then times real SET and GET requests. Every measured GET checks both HTTP
status and the returned value. SET acknowledgments are checked as well.

The default workload was measured across seven connection counts, with
three trials each. All 21 trials completed with zero errors.

| Check | Observed |
|---|---:|
| Successful operations | 26,757,630 |
| SET attempts | 13,378,815 |
| GET attempts | 13,378,815 |
| Node 0 successful requests | 8,918,122 |
| Node 1 successful requests | 8,920,564 |
| Node 2 successful requests | 8,918,944 |
| Measured duration per trial | 10.000048–10.001029 s |

The raw CSV and all 21 trial logs agree. Recalculation from recorded elapsed
time and successful counts matches every displayed throughput to rounding
precision. Request counts, node totals, error rates and reported medians
also reconcile. Average latency is computed from individual monotonic-clock
measurements in the benchmark; raw per-request timestamps are not retained.

See [RESULTS.md](RESULTS.md) for performance and
[raw trial data](results/20261209-065439-219901Z/trials.csv) for measurements.
The run can be independently reproduced with `python3 run.py`.

## Scope

The results represent a warm, fixed-keyspace, 50/50 alternating SET/GET
workload over persistent local TCP connections on one host. They do not
establish cross-host performance, cold inserts, or fault tolerance.
Replication and persistence are intentionally omitted. The independent
in-process diagnostics conducted before the TCP run are not leaderboard
scores and are excluded from this submission.
