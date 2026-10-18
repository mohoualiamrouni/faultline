# Development environment

The machine this repository is built on, what was verified on it, and the constraints that follow.
Verified on 2026-09-23. Re-check version numbers before trusting them.

## Host

| Item | Value |
|---|---|
| Machine | Windows 11 Home, Qualcomm Snapdragon X Elite X1E80100, 12 cores, ARM64, 15.6 GB RAM, no NVIDIA GPU |
| Linux | WSL 2, Ubuntu 24.04.2 LTS, aarch64, kernel 6.6.87.2-microsoft-standard-WSL2, systemd as PID 1 |
| Repository location | `~/faultline` in the Linux filesystem, never under `/mnt/c` (9p is slow) |
| WSL limits (`%UserProfile%\.wslconfig`) | `memory=11GB`, `processors=10`, `swap=6GB`, `autoMemoryReclaim=gradual`. Linux sees 10 GiB |
| Container runtime | Docker Engine 29.8.1 (docker-ce, Docker apt repo) inside the distro, Compose v5.5.1, buildx 0.37.1, storage driver overlayfs |
| Log rotation | `/etc/docker/daemon.json`: json-file, `max-size 10m`, `max-file 3` |
| Python | system python3 3.12.3, project managed by uv 0.12.18 |

Docker Desktop is deliberately not used. Docker Desktop for Windows on Arm is still Early Access, its
documented Windows requirements list Enterprise, Pro and Education but not Home, and it adds its own WSL
distros whose memory the Resource Saver does not return on Windows. Docker Engine in the distro needs no
Windows administrator rights and exposes a single memory knob, `memory=` in `.wslconfig`.

Ports published by containers are reachable from the Windows browser at `http://localhost:<port>` with the
default NAT networking mode and `localhostForwarding`. Verified: HTTP 200 on port 18080. Do not switch to
`networkingMode=mirrored`: inbound connections then require an elevated PowerShell to configure the
Hyper-V firewall.

## Disk is the binding constraint

`C:` is a single 236 GB volume, 13.5 GB free when this file was written. The OpenTelemetry Demo images
alone take 13.0 GB on disk (measured 2026-09-26), before Postgres, pgvector, Phoenix, Prometheus,
Grafana, the Hugging Face cache, the torch CPU virtual environment and the case snapshots. The distro disk (`ext4.vhdx`) grows on demand on
`C:` and does not shrink by itself unless the distro is converted with `wsl --manage Ubuntu --set-sparse true`.
Budget disk before any `docker pull`, and prune images after each campaign.

### Measured image footprint (2026-09-23)

Read from the registry manifests of the pinned versions, without pulling anything: the 28 images of the
demo compose files plus Postgres, pgvector, Redis, Phoenix, Prometheus, Grafana and Alertmanager come to
**4.93 GB of compressed layers**, so roughly **11 GB on disk** after extraction. All 34 resolve to a
`linux/arm64` manifest. The largest are `demo:*-opensearch` 863 MB, `demo:*-load-generator` 584 MB,
grafana 439 MB, phoenix 351 MB and `demo:*-kafka` 260 MB, all compressed.

Working budget for M0: about 11 GB of images, 2 to 5 GB of volumes once the load generator has been
running (OpenSearch indices and the Prometheus TSDB), 0.5 GB for the uv environment, plus headroom for
the WSL disk and Windows. Do not start `make demo-up` with less than 20 GB free on C:.

### Measured on disk (2026-09-26)

The 11 GB estimate above assumed about 2.2 GB on disk per GB of compressed layers. The factor measured
after the first full pull (`docker system df -v`) is higher:

| Images | Compressed | On disk | Factor |
|---|---|---|---|
| Demo, 29 images (with Alertmanager and the demo's Grafana 13.1.0 and Prometheus v3.13.1) | 3.84 GB | 13.0 GB | 3.4 |
| Core and LLMOps, 5 images (pgvector, Redis, Phoenix, Prometheus, Grafana 13.2.2) | 1.09 GB | 4.5 GB | 4.2 |
| All 34 pinned images | 4.93 GB | 17.5 GB | 3.6 |

The largest on disk are `demo:*-load-generator` 2.32 GB, `demo:*-opensearch` 2.16 GB, grafana 13.2.2
1.79 GB, phoenix 1.57 GB and the demo's grafana 13.1.0 1.49 GB. An unused `postgres:18.4` (0.67 GB) is
also present locally. Free space on C: went from 33 GB before `make demo-up` to 10 GB after it, 23 GB for
images, containers, volumes and the growth of `ext4.vhdx`. Use 3.6 for future estimates, not 2.2.

The first close-out run of `make demo-up` started with the guard lowered to 8 GB
(`make demo-up DEMO_MIN_FREE_GB=8`), an owner decision taken because every image was already local.
The default stays 20 GB for a machine that has not pulled the demo yet.

The measurement also confirmed the pinning trap below: resolving the compose files of tag 3.1.0 with the
`.env` they ship produced `ghcr.io/open-telemetry/demo:latest-*` references, not `3.1.0-*`.

## Docker under WSL: every start is a hard restart

dockerd never stops cleanly under this WSL. The guest journal of the 8 boots from 2026-09-23 to
2026-10-15 holds no `Processing signal 'terminated'`, `Daemon shutdown complete` or systemd
`Stopping docker.service` line (checked on 2026-10-17). Each session ended with the VM stopped from
outside (empty battery, Windows restart or shutdown), so for Docker every start is a restart
after a crash.

What that does to restart policies (Docker Engine 29.8.1, read in moby at tag `docker-v29.8.1` and
tested on this machine on 2026-10-17):
- At start, dockerd records exit code 255 for every container whose task disappeared
  (`daemon/daemon.go` l. 509-519). It then restarts every container whose policy asks for it
  (l. 563): `always`, `unless-stopped` unless stopped by hand, and `on-failure`, since 255 is a
  failure (`internal/restartmanager/restartmanager.go` l. 86-90). The docs say `on-failure`
  "doesn't restart the container if the daemon restarts". The code, and moby's own test
  `TestHardRestartWhenContainerIsRunning`, restart it after a hard stop (open bug moby#47846).
  With `unless-stopped`, the whole demo came back after each machine restart and ran from
  2026-10-11 to 2026-10-17, draining the battery and swapping about 4 GB.
- `docker update --restart=no` applies to a running container at once (docker/cli docs,
  `container_update.md` l. 69-71) and is written to disk (`daemon/update.go` l. 66,
  `daemon/container/container_unix.go` l. 327-332). dockerd never restarts a `no` container.
- Tested: on this daemon, an `on-failure` container switched to `no` while running stayed down
  when it exited with code 3, while an untouched one was restarted. In a Docker 29.8.1 daemon run
  inside `docker:29.8.1-dind` and killed with SIGKILL (a power cut), the switched container stayed
  down with exit code 255 after the restart, and the `on-failure` one was restarted.

The demo's policy follows (owner's decision of 2026-10-17). The overlay starts every demo
service with `on-failure`, so the demo survives its own start-up races: 19 of its 31 services
start once some dependency has started, not once it is healthy. `make demo-up` then sets every
demo container, the flag watcher included, to `no` once `make demo-check` passes
(`deploy/otel-demo/restart_no.sh`). Nothing comes back after a power cut; a container that dies
during a session stays dead, and the M1 acceptance run stops at once. Faultline's core services
keep `unless-stopped` and come back with dockerd.

## Modern standby: the screen off puts the machine to sleep

This machine enters modern standby when its screen turns off, with sleep set to Never. The
Windows system journal (Kernel-Power 506, "Idle Timeout") shows it on 2026-10-18 at 11:48 and
12:24 local time on mains, and at 13:56 on battery. What it does to the WSL VM depends on the
power source, measured during run 1 of the M1 acceptance (memory sampled every 15 s, 505 samples):
- on mains, the VM kept running through both sleeps: no gap in the samples;
- on battery, the 13:56 sleep froze the VM for 7 min 42 s (the single gap, 11:56:18 to 12:04:00
  UTC), the run's 30 s wait took 471 s, and the clock guard stopped the run before T0.

The acceptance run holds a Windows execution-state request for its whole duration
(`deploy/otel-demo/wake_request.ps1`: `SetThreadExecutionState` with `ES_CONTINUOUS`,
`ES_SYSTEM_REQUIRED` and `ES_DISPLAY_REQUIRED`), so the screen stays on and the idle timer never
fires. Three traps found while writing it (2026-10-18):
- PowerShell 5.1 reads the literal `0x80000003` as a negative Int32, and a null flags value made
  the call return a non-zero previous state while setting nothing: the return value alone proves
  nothing. The script calls twice and requires the second return, the state after the first call,
  to equal the flags; the run logs both values.
- Killing the WSL side of an interop process (`powershell.exe` started from the distro) leaves
  the Windows process alive. The request is released when the process's stdin closes: the run
  holds the write end of a pipe, so the release follows a clean end, a kill, or the VM going away.
- `powercfg /requests`, which would list the request, needs an elevated prompt; it is not used.

A closed lid or the power button still puts the machine to sleep: the request only stops the
idle timers.

## Power source and memory pressure during a long run

The acceptance run's power guard reads Windows' AC line status first
(`SystemInformation.PowerStatus.PowerLineStatus`, GetSystemPowerStatus's ACLineStatus: 0 offline,
1 online, 255 unknown) and `Win32_Battery.BatteryStatus` second (owner, 2026-10-18): the latter
mixes the battery's state with the line's, and leaves 10 (undefined) and 11 (partially charged)
unclassed, which some machines report on mains with charging limited. `PowerStatus.BatteryLifePercent`
is not used: a float printed with the locale's decimal separator ("0,99" on this machine), and an
unknown level maps to 1.0. Each reading starts a `powershell.exe` from the distro and takes about 1 s
(`deploy/otel-demo/power_status.ps1`, `windows_memory.ps1`).

Memory pressure: run 1 of the M1 acceptance (2026-10-18) pushed the Windows page file to 27.7 GB and
the VM's swap to 3.8 GB (owner). At 13:30 UTC that day, 4 h 20 min after boot, the VM's counters stood
at 18.7 million pages swapped in and 11.2 million out (71 GiB and 43 GiB in 4 KiB pages), with 1.5 GB
of the 16.4 GB available on the Windows side and 7.7 GB of the page file in use: thrashing, not a
little swap, concentrated in the run's 2 h 30 min (owner). Yet the VM's used memory (MemTotal minus
MemAvailable, sampled every 15 s) peaked at 7,272 MiB of 10,934 at 11:27 UTC, so Linux had over
3 GiB available while it swapped. The reading consistent with both facts: Windows itself was short of
memory (page file at 27.7 GB, under 2 GB available), and `autoMemoryReclaim=gradual` reclaims the
VM's memory through the cgroup `memory.reclaim` interface when the CPU looks idle, which pages
anonymous memory out to the VM's swap and in again when the services touch it. To be confirmed from
run 2's host CSV (`swap_used_mib` against `windows_available_mib`); `autoMemoryReclaim=dropcache`,
which returns the page cache only, is the setting to try if it holds, by the owner, in `.wslconfig`.

What the memory went to is only partly known: run 1 sampled the VM total and Jaeger (peak 764 MiB).
The five core containers, up since 09:18 UTC that day, reached these cgroup peaks: Phoenix 763 MiB,
Grafana 512 MiB, Prometheus 130 MiB, Postgres 114 MiB, Redis 36 MiB. Outside containers, at 18:30 UTC
with the demo down: the VS Code server in the distro 0.9 GiB over three node processes, Claude Code
0.4 GiB, Phoenix's server process 0.5 GiB. The per-container measurement of 2026-09-26 (above) is
the best figure for the demo's own containers until run 2.

The acceptance run now: stops Phoenix, Prometheus, Grafana and Redis before the demo starts (nothing
reads Redis yet; `make core-stop`, started again with `make up` at cleanup; postgres stays for the
change feed), samples every container's cgroup memory once a minute and prints the peaks since start
at cleanup (`m1-<stamp>-containers.csv`), logs the VM's swap activity (`/proc/vmstat` pswpin and
pswpout deltas, what vmstat shows as si and so), its swap in use, and Windows' available memory and
page file once a minute (`host_sampler`), and `snapshot record --host-samples` writes whether the
host swapped during the case's reference window and incident into `meta.json`, with the snapshot
marked degraded for latencies when a sampled minute swapped more than 16 MiB (SPEC 5.5): an
annotation of data quality, never a refusal. Not changed without the owner's decision: the demo's
load, `DEMO_LITE` (about 1 GB: Kafka, accounting, fraud-detection), the VS Code server.

## Architecture: everything is native arm64

Checked against the registries and package indexes: Docker Engine and Compose, the 25
`ghcr.io/open-telemetry/demo:3.1.0-*` images, postgres 18.4, pgvector 0.8.6-pg18, redis 8.8.3-alpine,
valkey 9.0.4, phoenix 20.15.0, prometheus v3.14, grafana 13.2.2, alertmanager v0.34.1, jaeger 2.19.0,
opensearch 3.7.0, otel collector-contrib 0.159.0, flagd v0.16.0, kafka 4.3.1, envoy, Pumba 1.2.1,
stress-ng, k6, Locust, kind, k3d, Helm, Chaos Mesh, Node 24 LTS, and the whole Python closure
(FastAPI, LangGraph, duckdb, psycopg, grpcio, lightgbm, scikit-learn, transformers, sentence-transformers,
drain3).

No qemu or binfmt emulation is installed, and none should be. Emulated timings would invalidate the
latency and CPU measurements that M2, M3 and M6 depend on. Suggested guard: a `make check-arch` target
that runs `docker buildx imagetools inspect` over the pinned image list and fails if `linux/arm64`
disappears from any of them.

`netem` works in the WSL kernel (`CONFIG_NET_SCH_NETEM=m`, verified with
`tc qdisc add dev lo root netem delay 1ms`), so network fault injection in M2 needs no extra module.

## Known traps, by milestone

### M0: OpenTelemetry Demo pinning
1. The `.env` shipped at tag 3.1.0 sets `DEMO_VERSION=latest`, and the `latest-*` tags are rebuilt nightly,
   so the 25 digests already differ from `3.1.0-*`. Pin `DEMO_VERSION=3.1.0`, ideally digests.
2. The same `.env` sets `IMAGE_VERSION=3.0.0`, which ends up in the `service.version` resource attribute.
3. The compose files are layered. A plain `docker compose up` starts neither Prometheus, nor Jaeger, nor
   OpenSearch. Use `-f compose.yaml -f compose.full.yaml -f compose.observability.yaml`.
4. The demo Makefile passes `--env-file .env --env-file .env.override`. A hand written `docker compose`
   command does not read `.env.override`.
5. The demo ships no Alertmanager, and its `prometheus-config.yaml` has no `alerting:` block. The Faultline
   overlay must add both the container and the configuration.
6. Everything is served behind one port: `http://localhost:8080/` (shop), `/feature`, `/grafana/`,
   `/jaeger/ui/`, `/loadgen/`.
7. The flagd UI at 3.1.0 has a scheduler that flips flags at random. Keep it stopped during labelled
   campaigns.
8. SPEC 5.2 lists mock-LLM flags that do not exist in 3.1.0. Read the flag names from the pinned JSON.

### M0 memory budget
The demo declares 7899 MiB of container limits (compose.yaml 4155, compose.full.yaml 1080,
compose.observability.yaml 2664), before `core.yml` and `llmops.yml`. The VM cap is 11 GB. Levers, in
order: drop `compose.full.yaml` (loses Kafka, accounting, fraud-detection and the `kafkaQueueProblems`
scenario), do not start `compose.agent.yaml` (1500 MiB) or `compose.profiling.yaml`, lower `LOCUST_USERS`,
develop against replay snapshots instead of the live demo, and never run TEI and the demo at the same
time. SPEC 5.1 asks for 16 GB; this machine has 15.6 GB, so long chaos campaigns belong on a cloud VM.

Measured on 2026-09-26 with the demo, core and LLMOps stacks all running and the load generator
active: 4324 MiB summed over containers, 5608 MiB used in the VM, 5325 MiB available, 291 MiB of swap.
Closest to their limit: the demo's Grafana at 174 MiB of 175 MiB during startup (142 MiB once
settled), kafka 533 of 620 MiB, opensearch 835 MiB of 1 GiB, ad 232 of 300 MiB. The demo's Grafana
is the first candidate for an OOM kill; raise its limit in the overlay if it restarts.

OpenSearch needed 92 s to start when the whole demo started at once, beyond the upstream health check
window of about 60 s, so the overlay sets its `start_period` to 120 s. Started alone it took 16 s. On a
cold start of the whole demo with the fix (2026-09-27, 29 containers created at once) it took 44 s and
`make demo-up` finished in 103 s: the start time varies by a factor of 2 between runs, and the 120 s
window covers the slowest one measured.

### Python packaging (before the first ML dependency)
On Linux, `torch` from PyPI declares CUDA 13 dependencies even with no GPU, which pulls about 2.5 GB of
unused NVIDIA wheels. Declare the CPU index in `pyproject.toml` first:

```toml
[[tool.uv.index]]
name = "pytorch-cpu"
url = "https://download.pytorch.org/whl/cpu"
explicit = true

[tool.uv.sources]
torch = { index = "pytorch-cpu" }
```

### M5: text embeddings inference
Use `ghcr.io/huggingface/text-embeddings-inference:cpu-arm64-1.9.4`. The `cpu-latest`, `cpu-1.9` and
`cpu-1.9.4` tags are amd64 only, so a check against `cpu-latest` gives a false negative. Parameterize
`TEI_IMAGE` by architecture so CI on amd64 keeps working. The arm64 build uses the candle and ort
backends without MKL: slower than x86, not blocking. RAM is the real limit, an XLM-R-large class model is
about 2.2 GB in fp32, so prefer Qwen3-Embedding-0.6B and run TEI with the demo stopped.

### M6: signal layer
Toto 2.0 is distributed as the `toto-models` package (import `toto2`, Python 3.12 or later), not `toto-ts`.
It depends on `torch>=2.4` with soft bounds, so it fits the main uv project. Weights: Toto-2.0-22m is 88 MB,
313m is 1251 MB. Start with 22m and measure per window latency on CPU. Fine tuning ModernBERT-base (149M)
on a few hundred log templates is feasible on these 12 cores: `flash-attn` has no aarch64 wheel and is
CUDA only, but the model card makes it optional, so use torch SDPA. The Oryon cores are ARMv8.7-A with
FEAT_BF16 and FEAT_I8MM, so bf16 autocast is available on CPU.

### M8: distillation and serving
Local training is out of reach for memory reasons, not architecture: an 8B model in bf16 is about 16 GB,
above the 15.6 GB of the whole machine, and there is no NVIDIA GPU, so no accelerated QLoRA and no GRPO.
Plan on Hugging Face Jobs for training runs and Hugging Face Inference Endpoints for evaluation runs that
need a GPU, with the replay environment (DuckDB over Parquet) running inside the job. For the gateway
`local` tier, prefer llama.cpp with a GGUF Q4_0 build (about 22 to 25 tokens per second for a 7B on this
CPU, tool calling through `llama-server --jinja`) over vLLM: the vLLM CPU backend on Arm has no AWQ, GPTQ
or INT8 support. Record this choice in an ADR.

### Node
START_HERE says Node 20 or later. Use Node 22 or 24 LTS on linux-arm64. Only needed from M7.
