# Benchmark sweep

Transport: TCP HTTP/1.1 (three independent processes or externally supplied nodes).

| Connections | Client threads | Valid / trials | Median ops/s | Median mean latency (ms) | Max error rate |
|---:|---:|---:|---:|---:|---:|
| 3 | 3 | 3/3 | 76,744 | 0.0391 | 0.0000% |
| 6 | 3 | 3/3 | 101,505 | 0.0591 | 0.0000% |
| 12 | 3 | 3/3 | 128,500 | 0.0933 | 0.0000% |
| 24 | 3 | 3/3 | 139,762 | 0.1717 | 0.0000% |
| 48 | 3 | 3/3 | 144,345 | 0.3324 | 0.0000% |
| 96 | 3 | 3/3 | 148,890 | 0.6446 | 0.0000% |
| 192 | 3 | 3/3 | 153,104 | 1.2538 | 0.0000% |

Highest median throughput: 153,104 ops/s, 192 connections, 3 client threads; mean latency 1.2538 ms.
Lowest median mean latency: 0.0391 ms, 3 connections, 3 client threads; throughput 76,744 ops/s.

Pareto-efficient settings (no other fully valid setting has both higher throughput and lower latency):
- 3 connections / 3 client threads: 76,744 ops/s, 0.0391 ms
- 6 connections / 3 client threads: 101,505 ops/s, 0.0591 ms
- 12 connections / 3 client threads: 128,500 ops/s, 0.0933 ms
- 24 connections / 3 client threads: 139,762 ops/s, 0.1717 ms
- 48 connections / 3 client threads: 144,345 ops/s, 0.3324 ms
- 96 connections / 3 client threads: 148,890 ops/s, 0.6446 ms
- 192 connections / 3 client threads: 153,104 ops/s, 1.2538 ms
