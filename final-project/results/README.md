# Course benchmark results

Full Pull and SOCI Lazy Loading were compared in a local Lima Linux VM. The six runs contain 400 completed pairs and 1,600 valid timed starts, with zero failures or retries. Each pair runs both strategies with a cold start and a same-workload warm restart under each strategy.

Start with [all-paired-differences.csv](all-paired-differences.csv) for all 800 paired observations across both cache states. The `profile` and `run` columns identify the source. Each run folder is named `<profile>-<UTC start time>`.

| Run | Purpose | Pairs | Timed starts |
| --- | --- | ---: | ---: |
| [main](main-20261126T044004Z/) | Full factorial course benchmark | 144 | 576 |
| [boundary](boundary-20261126T173003Z/) | Initial crossover follow-up | 48 | 192 |
| [boundary_refine](boundary_refine-20261126T183217Z/) | Denser crossover sampling and replication | 112 | 448 |
| [boundary_bandwidth](boundary_bandwidth-20261126T185744Z/) | Bandwidth comparison at 64 MiB | 24 | 96 |
| [boundary_size](boundary_size-20261126T191648Z/) | Image-size comparison at 100 Mbps | 24 | 96 |
| [scattered_sparse](scattered_sparse-20261126T203009Z/) | Sparse random-read follow-up | 48 | 192 |

## Findings

- **Startup versus completion.** Lazy Loading reached workload start sooner in all 144 main cold-start pairs. The total-time comparison below includes the work after startup, when Lazy Loading may still fetch data.

- **Access pattern.** In the main cold-start run, Lazy Loading had lower total time in 70 of 72 sequential pairs. Full Pull had lower total time in all 72 scattered pairs at the tested 10%, 40%, and 80% densities.
- **Sequential crossover.** At 64 MiB, 100 Mbps, and 15 ms target RTT, the refinement reproduced Lazy Loading's win at 80% in all eight pairs. At 85%, Full Pull won seven of eight, with a median advantage of 72 ms. The median changes sign between 80% and 85%. At 30 ms, the median favored Lazy Loading at 60% and 75% and Full Pull at 70% and 80%, with mixed wins at all four points. The results support a region of mixed outcomes at that RTT.
- **Bandwidth and image size.** At 15 ms target RTT, lowering bandwidth to 25 Mbps at 64 MiB or increasing the image to 1 GiB at 100 Mbps moved the observed sequential crossover to 90%–100%. At 30 ms, both follow-ups switched between 80% and 90%. These comparisons use separate runs on the same local setup.
- **Sparse scattered reads.** At 100 Mbps, both image sizes and both RTT settings favored Lazy Loading in all 16 cold pairs at 1%. Its median payload traffic was about 44–50% of Full Pull's. At 5% and 10%, Full Pull won all 32 pairs, and Lazy Loading's median payload traffic was about 96–100% of Full Pull's. The observed crossover falls between 1% and 5% in this run.
- **Warm restarts.** The median absolute total-time gap was about 7 ms in the main run and 4–24 ms across the follow-ups. Cold and warm results answer different timing questions and should be analyzed separately.

## Files in each run

- `paired-differences.csv` contains one row per pair and cache state. `delta_total_ms` is Full Pull time minus Lazy Loading time. Positive values favor Lazy Loading. `delta_startup_ms` uses the same sign for the time up to workload start.
- `summary.csv` reports the median, minimum and maximum paired total-time difference by condition and cache state.
- `network-calibration.csv` reports the configured and measured network values and signed differences (measured minus target). Each row is a pre-run probe for one network condition. The sparse random-read run measured 20.6 and 38.6 ms for the 15 and 30 ms targets and recorded warnings. Use the measured values when comparing that run's network conditions with other runs.
- `trials.jsonl` records raw timing, workload checksums, transfer counters, and run events. `resolved-config.json` records the selected cases. `manifest.json` records the image catalog and runtime environment.

Use `run`, `pair_id`, and `start_state` as the combined table's row key. Matching conditions and blocks may reuse a pair ID and workload trace across runs. Cold and warm observations within a pair are linked. Compare repeated conditions within each run before pooling them. Network probe values in trial records are shared by all trials using that setting in the run.
