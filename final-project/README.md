# When Should Containers Use Lazy Loading?

Compare containerd Full Pull and SOCI Lazy Loading on a local Linux VM. The primary outcome is the difference in total time from a launch request to completion of a controlled read workload. Startup latency and registry traffic help explain where the two strategies spend time.

## Run the course experiment

Use a dedicated Ubuntu 24.04 Linux VM with a native guest architecture and a
guest-local filesystem. On macOS with Lima, one way to create the guest is shown
below. Set its allocation to match the host's available resources.

```sh
limactl start --name=cc-final --vm-type=vz --cpus=4 --memory=16 --disk=40 template://ubuntu-lts
tar --exclude=.build --exclude=results --exclude=__pycache__ -cf - . |
  limactl shell cc-final bash -c 'mkdir -p "$HOME/cc-final-project" && tar -xf - -C "$HOME/cc-final-project"'
limactl shell cc-final
cd ~/cc-final-project
```

Run the host-side commands from this project directory. In an existing VM, copy
the source to a guest-local directory and start with the guest commands below.
The runner binds traces from the guest filesystem and keeps measured snapshotter
state on the guest SSD-backed disk.

```sh
bash environment/vm/install-tools.sh
python3 -m unittest discover -s tests -v
python3 -m runner plan --profile pilot --one-pair
python3 -m images.build --profile main
sudo python3 -m runner run --profile pilot --one-pair --host-label "local-arm64-vz-ssd"
```

Building the image catalog prepares both payload sizes offline. The one-pair
smoke test chooses the smallest image, highest bandwidth, and lowest RTT from the
selected profile, and measures both starts for both strategies. Once it passes,
run the pilot without `--one-pair`. To include the smoke-test pair in that
pilot, pass the smoke-test run directory via `--resume` and use the same host
label. For the full pilot or an independent new run, omit `--resume`.

```sh
sudo python3 -m runner run --profile pilot --host-label "local-arm64-vz-ssd"
RUN_PATH='results/pilot/your-config-id/your-run-id'
sudo python3 -m analysis.summary "$RUN_PATH"
```

Use the concrete run path printed by the runner in place of the placeholders.
Once the pilot confirms the loading paths and timing budget, select
`--profile main` for the full matrix. Timeouts and invalid loading paths are logged as failed pairs while the runner continues. Setup and data-integrity errors stop the run.
After inspecting its logs, use `--resume <run-path>` with the same profile,
resolved configuration, software, images and host label to skip committed pairs.
A half-finished pair is retried from the cold boundary for both strategies.
Use `--pair-id` with an ID from `plan` to target a particular pair.

The runner writes new runs to `results/<profile>/<config-id>/<run-id>/`. The directory
uses a short prefix of the config hash, and `manifest.json` retains the full hash.
`resolved-config.json` preserves the exact selected conditions.
`trials.jsonl` contains measurements, network calibration and attempt outcomes,
while `registry-requests.jsonl` records individual responses.
`pairs/` contains traces and per-strategy logs. The summary command emits
`paired-differences.csv` and `summary.csv`. Positive differences favor Lazy
Loading. Follow-up profiles select their levels from `matrix` in
`config/experiment.json`. Each run records its resolved settings alongside the
measurements.

## Experiment specification

The six completed course runs use one folder per run under
[`results/`](results/README.md), named by profile and UTC start time.
Use the [combined paired CSV](results/all-paired-differences.csv) to analyze
all six runs together.

The table summarizes the current plan. [`config/experiment.json`](config/experiment.json) is the source of truth for runnable settings.

| Factor | Course experiment setting | Definition |
| --- | --- | --- |
| Access density | 10%, 40%, 80% | Unique payload bytes read divided by uncompressed payload bytes. Record the realized density after rounding to whole read blocks. |
| Access pattern | Sequential, random scattered | Sequential reads a contiguous prefix. Random scattered samples blocks across the payload without replacement and reads them in randomized order. Both use 64 KiB reads. |
| Bandwidth | 25, 100 Mbps | Target registry-to-client rate. Record the calibrated achievable rate separately. |
| RTT | 15, 30 ms | Target round-trip time between the client and registry. Cross both RTTs with both bandwidths and record measured RTT. |
| Payload size | 64 MiB, 1 GiB | Uncompressed binary payload size. Record its compressed layer size and the total compressed application layer size separately. |
| Cache state | Client cold, same-workload warm restart | Measure both states in order within each strategy's sequence. |
| Loading strategy | Full Pull, Lazy Loading | containerd with OverlayFS for Full Pull and containerd with SOCI for Lazy Loading. |
| Client hardware | Local Linux VM targeting 4 vCPU, 16 GiB RAM, SSD backing | Use one fixed VM configuration and physical host throughout the measured campaign. |

### Image and workload controls

Use a reproducible binary payload with a fixed generator and seed. Keep the base image, binary file layout, compression settings, and image layer structure fixed across sizes. Build each size with a single dedicated payload layer in OCI `tar+gzip` format. Record compressed sizes and layer digests. Verify that both strategy variants share the same ordered application layer digests.

Use SOCI Index Manifest v2 so the lazy path can reuse the original compressed layer blobs. Record the original and SOCI-enabled artifact digests separately. Fix the SOCI span size and minimum indexed layer size in the configuration, and verify that the payload layer is indexed and remotely mounted for both image sizes. The initial profile disables background fetching to isolate demand reads. A future comparison can rerun selected cases with the default fetch behavior. [SOCI Index Manifest v2](https://github.com/awslabs/soci-snapshotter/blob/main/docs/soci-index-manifest-v2.md) · [SOCI CLI options](https://github.com/awslabs/soci-snapshotter/blob/main/docs/cli-usage.md)

Use the same trace for both strategies and for cold and warm within each repetition. Persist its seed or digest and verify that both strategies report the same checksum. Scattered 64 KiB reads may touch most 4 MiB spans even at low logical density. Use registry response bytes and range requests to measure how much data the client actually fetched.

### Local hardware and cloud reference sizes

Run the course campaign on one local host with a Linux client VM and SSD-backed virtual storage. Use a native-architecture guest where available. Choose one feasible VM allocation before the pilot. If the host cannot comfortably support the target while running the registry and host OS, record the actual allocation and use it throughout the pilot and main campaign. Record the host architecture and CPU model, guest allocation, hypervisor, Linux kernel, virtual disk configuration, registry placement, and runtime and snapshotter versions. Run one measured sequence at a time.

| Reference | vCPU | RAM | Storage | Source |
| --- | ---: | ---: | --- | --- |
| Local course VM target | 4 | 16 GiB | SSD-backed virtual disk | Course experiment configuration |
| AWS EC2 `m7i.xlarge` | 4 | 16 GiB | EBS-only. General-purpose SSD (gp3) is an example volume choice | [EC2 M7i size table](https://aws.amazon.com/ec2/instance-types/m7i/) · [EBS SSD specifications](https://docs.aws.amazon.com/ebs/latest/userguide/general-purpose.html) |
| Azure `Standard_D4as_v5` | 4 | 16 GiB | Managed storage. The VM has no local temporary disk and supports SSD disk types | [Azure Dasv5 specifications](https://learn.microsoft.com/en-us/azure/virtual-machines/sizes/general-purpose/dasv5-series) |

These vendor tables establish that 4 vCPU and 16 GiB is an offered general-purpose cloud VM size. CPU architecture, storage behavior, and measured performance depend on the environment. The course results characterize the recorded local setup. Cloud or second-host replication is future work.

### Trial protocol and outcomes

1. Start each strategy sequence with fresh containerd, nerdctl and SOCI state directories in the dedicated Linux guest. The registry keeps its OCI catalog and page cache across client resets. Start the campaign on a freshly booted guest when practical. The runner isolates client state per sequence without rebooting the guest; host and guest kernel state outside those stores can persist.
2. Run the cold trial. Then remove the container, retain the image, snapshots, and caches that strategy populated, and launch a new container with the same trace. Use the same local image reuse policy for both strategies during warm restart.
3. Restore the client before starting the other strategy. Randomize which strategy runs first within each pair and reuse the configured seed for schedule reproduction. Distribute main repetitions across run blocks.
4. Keep client reset and network calibration outside the timed intervals. Shape only the private registry link through a transit bridge. Apply delay on the port leading to each receiver, and apply the bandwidth limit on the port leading to the client. Calibrate using the median of five idle ping replies and a 10-second reverse single-stream TCP iperf3 test after a three-second warmup. At the start of each session, measure every pending network profile before any container trial. Keep the configured delay and rate fixed. Record observed RTT samples and TCP goodput. Missing ping replies and deviations from the reference ranges produce warnings. Failures that prevent applying the settings or completing the TCP probe stop the run. Capture raw timing, registry requests and bytes, failures, and evidence of snapshotter fallback. A cold lazy trial needs both a fresh SOCI FUSE mount and a range response for the payload layer. A cold Full Pull needs enough payload bytes served before the workload starts to cover the whole compressed layer.

| Metric | Definition |
| --- | --- |
| Startup latency | Launch request, immediately before image resolution or pull, to `READY` before the workload begins reading the payload |
| Workload time | `READY` to `DONE` after the workload completes its reads |
| Total time | Launch request to `DONE` |
| Registry traffic | HTTP body bytes written by the registry and request counts, attributed to the phase in which each request starts. Includes range responses. |
| Paired outcome | Full Pull total time minus Lazy Loading total time for the same condition, start state, and repetition |

Warm restart means the same workload has already completed once under the same strategy. Treat the cold and warm observations as linked within a sequence. The published 1%, 28%, 53–54%, 80%, and 95% values describe measured occupancy of a cache partition prefilled with chunks from other images. A future partial-prewarm experiment can deliberately touch 80% of the benchmark payload and measure trace overlap. A future capacity experiment should define the cache layer, byte accounting, and eviction behavior. [Kliukovkin, *The Lazy Pod That Lies*, Section VI-C and Table IV](https://arxiv.org/abs/2608.19412)

## Experiment profiles

The runner selects one named profile and loads one experiment file. Expand the Cartesian product of the axes under `matrix`. Profile `select` restricts the named axes to listed values while inheriting every other axis. Then append complete `extra_cases` and reject duplicates or values outside the shared matrix. Each resulting case runs both strategies and measures the ordered start sequence. A repetition is a full pass over the selected cases.

| Profile | Cases before strategy and cache state | Strategy sequences per repetition | Measurements per repetition | Planned repetitions |
| --- | ---: | ---: | ---: | ---: |
| Pilot | 9 | 18 | 36 | 1 |
| Main | 48 | 96 | 192 | 3 |
| Boundary | 6 | 12 | 24 | 8 |

The pilot crosses two image sizes with both bandwidths and both RTTs at 80% scattered reads. The extra 10% sequential case at 1 GiB, 25 Mbps, and 30 ms checks that SOCI can avoid transferring unused data. The pilot should verify both loading paths, warm reuse, cold reset, matching checksums, and target network conditions. Record complete sequence wall time, including reset and preparation, to estimate the main campaign against the 12–24 hour budget.

The main profile yields 96 factor combinations once cache state is included. Three repetitions produce 288 strategy sequences with fresh client state and 576 timed starts. Use paired total-time differences to locate a crossover interval. Add density points or repeat cases where differences are small or noisy. Report timings and crossover intervals observed at the tested settings.

The boundary profile follows up on the near-tie observed in the main run. It fixes the payload at 64 MiB, the bandwidth at 100 Mbps, and the trace to sequential reads. It crosses 80%, 90%, and 100% density with 15 and 30 ms RTT. Eight repetitions give 48 pairs and 192 timed starts. Use the existing image bundle.

```sh
python3 -m runner plan --profile boundary
sudo python3 -m runner run --profile boundary --host-label "local-arm64-vz-ssd"
```

### Follow-up campaign

All four profiles cross the listed densities with 15 and 30 ms target RTT.
Each pair measures both strategies under cold and warm restart conditions.

| Profile | Payload | Bandwidth | Read pattern | Density (%) | Repetitions | Pairs |
| --- | --- | --- | --- | --- | --- | ---: | ---: |
| `boundary_refine` | 64 MiB | 100 Mbps | Sequential | 60, 70, 75, 80, 85, 90, 100 | 8 | 112 |
| `boundary_bandwidth` | 64 MiB | 25 Mbps | Sequential | 80, 90, 100 | 4 | 24 |
| `boundary_size` | 1 GiB | 100 Mbps | Sequential | 80, 90, 100 | 4 | 24 |
| `scattered_sparse` | 64 MiB, 1 GiB | 100 Mbps | Random scattered | 1, 5, 10 | 4 | 48 |

Use `boundary_refine` to repeat the previous boundary points and sample below
and between them. Compare the matched 80%, 90%, and 100% conditions to assess
bandwidth and payload size separately. Use `scattered_sparse` to see whether
very sparse random reads transfer less payload and change the relative timing.
The 10% condition anchors the comparison to the main run. The same seed
reproduces workload traces at matching condition and block IDs. Keep profile
and run IDs in the analysis and compare repeated conditions across sessions.

With the existing image bundle, run the profiles serially in the guest:

```sh
sudo bash -c '
  set -e
  for profile in boundary_refine boundary_bandwidth boundary_size scattered_sparse; do
    python3 -m runner run --profile "$profile" --host-label "local-arm64-vz-ssd"
  done
'
```

The loop stops if a profile exits with an error. Resume that run with
`--resume` and use the printed results path. Then start any profiles that
the loop did not reach.

## Development layout

Follow the role-based directory structure used in Assignment 3. Keep study choices in the experiment config and pass the resolved case into each component.

| Directory | Responsibility |
| --- | --- |
| `config/` | Versioned experiment settings and profile selection |
| `benchmark/` | Generate deterministic traces, read payloads, and emit timing markers and checksums |
| `images/` | Build and index OCI images, then record their digests and sizes |
| `environment/` | Set up the VM and registry, calibrate the network, and reset client state |
| `runner/` | Load and validate the config, schedule paired trials, and collect raw records |
| `analysis/` | Read saved records, compute paired differences, and generate tables and plots |
| `tests/` and `results/` | Verification code and generated run artifacts, respectively |

The workload should run independently of the VM and registry setup. Analysis should work from saved results. Keep identifiers and units explicit, and use brief English comments above important functions or code blocks to explain assumptions such as the reset boundary or how paired trials share a trace. Save the resolved config with each campaign so subsequent edits cannot change the interpretation of earlier results.
