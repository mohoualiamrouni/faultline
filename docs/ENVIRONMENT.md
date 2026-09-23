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
alone need 14 GB, before Postgres, pgvector, Phoenix, Prometheus, Grafana, the Hugging Face cache, the
torch CPU virtual environment and the case snapshots. The distro disk (`ext4.vhdx`) grows on demand on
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

The measurement also confirmed the pinning trap below: resolving the compose files of tag 3.1.0 with the
`.env` they ship produced `ghcr.io/open-telemetry/demo:latest-*` references, not `3.1.0-*`.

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
