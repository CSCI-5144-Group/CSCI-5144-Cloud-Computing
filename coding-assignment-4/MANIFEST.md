# Submission manifest

| File | Purpose |
|---|---|
| Cargo.toml, Cargo.lock | Rust build configuration and pinned dependencies |
| src/lib.rs | Hashing, shard storage and HTTP API |
| src/bin/server.rs | TCP HTTP server |
| src/bin/benchmark.rs | Distributed benchmark and response validation |
| run.py | Cluster launcher, repeated trials and reports |
| tests/cluster.rs | Functional, concurrency and HTTP keep-alive tests |
| Dockerfile, compose.yaml | Optional three-container deployment |
| .dockerignore, .gitignore | Build and local file exclusions |
| README.md | Design, execution and reproduction instructions |
| RESULTS.md | Live TCP benchmark summary |
| VERIFICATION.md | Verification checks and measurement scope |
| MANIFEST.md | This file list |
| results/20261209-065439-219901Z/config.json | Submitted benchmark configuration |
| results/20261209-065439-219901Z/trials.csv | All 21 raw trial measurements |
| results/20261209-065439-219901Z/summary.md | Per-configuration statistics |
| results/20261209-065439-219901Z/w*-t*-trial*.txt | Individual trial logs (21 files) |
| results/20261209-065439-219901Z/node*.log | Server startup logs (3 files) |

Build artifacts, early in-process diagnostics and unsuccessful preflight
attempts are excluded from the archive. Run `python3 run.py` to rebuild
the binaries and reproduce the benchmark.
