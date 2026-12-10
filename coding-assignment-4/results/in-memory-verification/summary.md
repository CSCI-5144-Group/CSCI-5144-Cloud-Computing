# Benchmark sweep

**IN-PROCESS HTTP TEST ONLY — not a network or leaderboard score.**

| Connections | Client threads | Valid / trials | Median ops/s | Median mean latency (ms) | Max error rate |
|---:|---:|---:|---:|---:|---:|
| 3 | 3 | 3/3 | 435,462 | 0.0069 | 0.0000% |
| 12 | 3 | 3/3 | 451,391 | 0.0265 | 0.0000% |
| 24 | 3 | 3/3 | 455,365 | 0.0526 | 0.0000% |
| 48 | 3 | 3/3 | 453,996 | 0.1056 | 0.0000% |
| 96 | 3 | 3/3 | 462,320 | 0.2073 | 0.0000% |

Highest median throughput: 462,320 ops/s, 96 connections, 3 client threads; mean latency 0.2073 ms.
Lowest median mean latency: 0.0069 ms, 3 connections, 3 client threads; throughput 435,462 ops/s.

Pareto-efficient settings (no other fully valid setting has both higher throughput and lower latency):
- 3 connections / 3 client threads: 435,462 ops/s, 0.0069 ms
- 12 connections / 3 client threads: 451,391 ops/s, 0.0265 ms
- 24 connections / 3 client threads: 455,365 ops/s, 0.0526 ms
- 96 connections / 3 client threads: 462,320 ops/s, 0.2073 ms
