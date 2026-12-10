# Coding Assignment 4 — Distributed Key-Value Store Leaderboard

A performance-oriented three-node in-memory KV store in Rust.

**[Benchmark results](RESULTS.md)** · [File manifest](MANIFEST.md) · [Verification](VERIFICATION.md)

## Run

Requirements: Rust/Cargo 1.86+ and Python 3.9+. Docker is optional.

### Native (recommended)

```sh
python3 run.py
```

Builds release binaries, starts three independent TCP servers (ports 18081–18083),
runs the benchmark and stops the servers. Results are written to `results/`;
a successful live run updates `RESULTS.md`. The default sweep takes about five minutes.
This is also the command to reproduce the submitted results from source.

### Docker

```sh
docker compose up -d --build
python3 run.py --external
docker compose down
```

Runs the same three servers in separate containers. Compare scores only under
the same deployment and workload.

### Optional benchmark settings

```sh
python3 run.py --workers 6 --keys 3000 --seconds 2 --warmup 0.5 --trials 1 --no-publish
python3 run.py --workers 12 24 48 96 --client-threads 2 4 --trials 3
```

The first command is a quick smoke test; the second sweeps concurrency and
client threads. Use `--help` for further settings, including `--mode set|get|mixed`,
`--server-threads`, and `--nodes IP0:PORT,IP1:PORT,IP2:PORT` with `--external`.

## Architecture

- Client-side sharding: FNV-1a(key) modulo 3 selects the node directly.
- Rust, Tokio and Hyper: asynchronous HTTP/1.1 with persistent connections.
- 64 independently locked hash maps per node; validated JSON bytes are stored
  directly and reused for GET responses.
- No centralized router, replication, persistence or per-request logging.
  A failed node makes its shard unavailable; the other shards remain independent.

## Benchmark

Default workload: 30,000 keys, 128-byte values, 50% SET and 50% GET,
3–192 connections, three trials per configuration. Each trial uses a 2-second
warm-up and a 10-second measured interval. The client verifies every GET.
Setup is excluded; in-flight requests are included until completion.

- Throughput = successful operations / elapsed seconds.
- Average latency = sum of request latencies / attempted requests.
- Error rate = failed operations / attempted operations × 100%.

The summary reports medians of valid trials, including per-trial error counts.
Each request is counted once; no batching or hidden retries are used.

## HTTP API

Requests must reach the key's assigned node.

| Method | Path | Body / response |
|---|---|---|
| POST or PUT | /key | JSON body `{"value": ...}`; returns 200 |
| GET | /key | Returns `{"value": ...}` or 404 |
| DELETE | /key | Returns 200 or 404 |
| GET | /_health | Node ID and health status |

Wrong-node requests return 409. Keys use URL-safe ASCII; bodies are limited to 1 MiB.

An independent HTTP benchmark can route a key to port `18081 + owner` using
64-bit FNV-1a of the key bytes (without the leading slash):

```python
h = 0xcbf29ce484222325
for b in key.encode("ascii"):
    h = ((h ^ b) * 0x100000001b3) & 0xffffffffffffffff
owner = h % 3
```

## Tests

```sh
cargo test --locked
```

See [RESULTS.md](RESULTS.md) for current measured results and their scope.
In-process diagnostics are not live TCP leaderboard scores.
