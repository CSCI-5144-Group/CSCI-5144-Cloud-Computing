# Benchmark sweep

Transport: TCP HTTP/1.1 (three independent processes or externally supplied nodes).

| Connections | Client threads | Valid / trials | Median ops/s | Median mean latency (ms) | Max error rate |
|---:|---:|---:|---:|---:|---:|
| 3 | 3 | 3/3 | 13,999 | 0.2142 | 0.0000% |
| 6 | 3 | 3/3 | 18,440 | 0.3253 | 0.0000% |
| 12 | 3 | 3/3 | 29,367 | 0.4085 | 0.0000% |
| 24 | 3 | 3/3 | 42,459 | 0.5651 | 0.0000% |
| 48 | 3 | 3/3 | 59,434 | 0.8074 | 0.0000% |
| 96 | 3 | 3/3 | 75,792 | 1.2662 | 0.0000% |
| 192 | 3 | 3/3 | 84,928 | 2.2598 | 0.0000% |

Highest median throughput: 84,928 ops/s, 192 connections, 3 client threads; mean latency 2.2598 ms.
Lowest median mean latency: 0.2142 ms, 3 connections, 3 client threads; throughput 13,999 ops/s.

Pareto-efficient settings (no other fully valid setting has both higher throughput and lower latency):
- 3 connections / 3 client threads: 13,999 ops/s, 0.2142 ms
- 6 connections / 3 client threads: 18,440 ops/s, 0.3253 ms
- 12 connections / 3 client threads: 29,367 ops/s, 0.4085 ms
- 24 connections / 3 client threads: 42,459 ops/s, 0.5651 ms
- 48 connections / 3 client threads: 59,434 ops/s, 0.8074 ms
- 96 connections / 3 client threads: 75,792 ops/s, 1.2662 ms
- 192 connections / 3 client threads: 84,928 ops/s, 2.2598 ms
