# KV Store Benchmark

- Host: Windows-10-10.0.26200-SP0
- Workload: 1000 keys, 128 ASCII bytes per value, client counts [8], 1 planned trials per configuration.
- Each phase runs for 1 measured seconds after 0.2 warm-up seconds. Workers repeatedly traverse disjoint key partitions until the deadline. In-flight requests finish before the phase ends.
- Each configuration starts on fresh processes. An untimed seed PUT and verification GET prepare the dataset. Timed PUT updates existing keys. Timed GET verifies the latest values.
- Throughput counts successful operations per second of wall time. Latencies are client-observed. Each result is the median of the corresponding trial metric. p99 is calculated per trial using the nearest-rank method.
- The single-node configuration writes one copy. Two and three nodes write two copies. All containers share the same Docker host.

- HTTP access and routine operation logs are suppressed for both systems. Warnings and errors remain visible. Benchmark progress is printed by the client.
| Clients | System | Nodes | Copies per key | Phase | Valid / planned trials | Throughput (ops/s) | Mean (ms) | p99 (ms) | Errors |
| ---: | :--- | ---: | ---: | :--- | ---: | ---: | ---: | ---: | ---: |
| 8 | assignment3 | 1 | 1 | PUT | 1 / 1 | 131 | 60.53 | 93.86 | 0 |
| 8 | assignment3 | 1 | 1 | GET | 0 / 1 | — | — | — | 129 |
| 8 | assignment3 | 2 | 2 | PUT | 1 / 1 | 106 | 74.06 | 94.21 | 0 |
| 8 | assignment3 | 2 | 2 | GET | 0 / 1 | — | — | — | 159 |
| 8 | assignment3 | 3 | 2 | PUT | 1 / 1 | 100 | 79.21 | 99.85 | 0 |
| 8 | assignment3 | 3 | 2 | GET | 0 / 1 | — | — | — | 142 |

## Run issues

- assignment3, 1 nodes, trial 1, GET: 129 errors. First error: GET bench-00000128: returned key or value did not match
- assignment3, 2 nodes, trial 1, GET: 159 errors. First error: GET bench-00000104: returned key or value did not match
- assignment3, 3 nodes, trial 1, GET: 142 errors. First error: GET bench-00000104: returned key or value did not match

[Charts](charts.html) · [Per-trial data](trials.csv)
