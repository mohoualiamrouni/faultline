# Changelog

All notable changes to this project are recorded here. Format:
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Versioning: [SemVer](https://semver.org/).

## [Unreleased]

### Added
- uv project skeleton with ruff, mypy strict and pytest; Makefile with every documented target.
- `faultline` CLI with `version` and `verify-frozen`.
- Typed error hierarchy in `faultline.domain.errors`.
- Domain contracts from SPEC 6.8 in `faultline.domain.contracts`, plus `Budget` and the
  `UtcDatetime` type (naive timestamps rejected, others normalized to UTC). No floating claim: every
  claim in a report reaches evidence through its citations. `Budget.deadline()` fixes the absolute
  deadline once per investigation.
- Configuration: `faultline.config.settings.Settings` (SPEC 14, secrets masked, `require()` fails only
  when a secret is used), `config/models.yaml`, `config/pricing.yaml` (verified 2026-09-24),
  `config/budgets.yaml`, a complete `.env.example`, and `faultline config show`.
- Self-telemetry: structlog JSON logs with ISO-8601 UTC timestamps, `investigation_id` and `case_id`
  bound per context, standard library logs rendered the same way, secret-looking keys masked; an
  OpenTelemetry tracer provider for service `faultline` that exports to Phoenix over OTLP/HTTP only
  when `FAULTLINE_OTLP_ENDPOINT` is set.
- Prompt loader (`faultline.prompts_loader`, SPEC 6.3): `prompts/<agent>/<name>.yaml` validated at
  load (semver version, known tier, id equal to its path, `output_model` a strict pydantic model
  under `faultline.`), templates rendered in a Jinja2 sandbox with strict undefined, missing and
  unused variables rejected, and a SHA-256 `content_hash` over all fields. First prompt:
  `prompts/gateway/probe.yaml` for the live gateway test.
- LLM gateway core (`faultline.llm`, SPEC 6.2): `LLMGateway.structured` renders a prompt, calls
  the tier's provider under a timeout capped by the investigation deadline, prices every attempt
  from `config/pricing.yaml`, charges it to a shared `BudgetTracker` (calls, tokens, USD,
  deadline; `BudgetExceeded` names the limit), validates against the output model with one
  repair turn (`prompts/gateway/repair.yaml`), and emits one span per attempt with OpenTelemetry
  GenAI attributes plus prompt id, version, hash, cost and attempt. `FakeLLM` scripts providers
  in tests.
- Providers (`faultline.llm.providers`): Anthropic through the async SDK (structured output via
  `output_config`, prompt caching on the system prompt, cache writes split by TTL) and any
  OpenAI-compatible endpoint (vLLM, llama.cpp, Ollama). Errors carry the status code and request
  id only. `faultline.llm.factory.build_gateway` builds the configured providers and refuses to
  start with `ANTHROPIC_LOG` or `OPENAI_LOG` set. The budget holds each call's worst case while
  it is in flight, and charges a timed-out call at its worst case. `make test-live` runs one paid
  fast-tier call and appends its cost to `data/live/cost-log.jsonl`.
- Call records carry `reserved_tokens` and `reserved_usd` (the worst case held on the budget)
  next to the actual usage and cost. ADR 0003 records typed parameters per tool, implemented
  in M1.
- `faultline.security.sanitize`: prompt variables must be `SanitizedText` (invisible and control
  and format characters removed after NFKC normalization, secrets and e-mail addresses masked,
  length capped with the cut recorded on the call record). Secret patterns moved
  to `faultline.security.redaction`, shared with the log renderer.
- `faultline.llm.types.RepairCause` and `ValidationFailure`: the cause of each validation repair
  (invalid JSON, extra field, missing field, invalid type, constraint).
- `deploy/compose/core.yml` (Postgres with pgvector, Redis) and `deploy/compose/llmops.yml`
  (Phoenix, Prometheus, Grafana), loopback-only ports, health checks and memory limits; images
  pinned with their digests in `deploy/images.txt`; `make up`, `make down`, `make check-arch`,
  `make compose-config`, and a free-disk guard.
- OpenTelemetry Demo 3.1.0 (`deploy/otel-demo/`): `fetch.sh` downloads the release and checks
  its SHA-256 and the commit its tar header embeds (`verify_archive.sh` compares an archive
  with that commit before a checksum is ever updated), `demo.env` pins `DEMO_VERSION` and `IMAGE_VERSION`, and an overlay adds
  Alertmanager with an always-firing watchdog rule and publishes six loopback-only ports. All 29
  images are pinned with digests. New targets: `make demo-fetch`, `demo-config`, `demo-up`,
  `demo-down`, `demo-alert-test`.
- `faultline.evals.manifest`: SHA-256 manifest check of the frozen evaluation data, run in CI and pre-commit.
- GitHub Actions CI (`check`, `verify-frozen`) and pre-commit hooks.
- `make check-frozen-diff`: pull requests fail on any change under `evals/datasets/frozen/`;
  `.github/CODEOWNERS` covers that directory.
- README quickstart: requirements, installation, configuration, and every command.
- ADRs 0001 to 0004, accepted by the owner on 2026-09-27. ADR 0004 names the prompt-injection
  pattern of each stage.
- `make phoenix-check`: one FakeLLM gateway call exported to Phoenix, read back through its REST
  API, to show how Phoenix reads the token and cache attributes. The gateway emits the cache
  write count under the current name and under `gen_ai.usage.cache_creation.input_tokens`, which
  Phoenix 20.15.0 reads, with the same value, until Phoenix reads the current name.
- MIT license.

- Telemetry layer, replay side (M1 slice 2): the `TelemetryBackend` protocol and canonical result
  types (`faultline.telemetry`); timestamp parsers for every backend shape that normalize to UTC
  and reject naive text; the metric catalog of named PromQL templates with `catalog_sha256` and
  grid alignment; deterministic OK-trace selection; the snapshot format (SPEC 5.5, with the M1
  history, control and incident windows and a `meta.json` manifest holding the catalog hash,
  step, redaction version, sampling rate and file hashes); and the replay backend over DuckDB,
  which refuses tampered snapshots, snapshots from another catalog and windows outside the data,
  and locks DuckDB so it can read no file after loading. New dependencies: `duckdb`, `pyarrow`.
- Tool layer (M1 slice 3): `ToolRegistry` with agent allowlists, window clamping to the
  investigation, tool-call budget charging, repeated-call dedupe, a per-query cache and timeouts;
  every call writes one `Evidence` row whose `QuerySpec` replays to the same `full_result_sha256`,
  failures included. Digests are built from the full result only and fitted to a token budget
  (default 800, estimated as UTF-8 bytes / 3). Tools: `metrics.service_kpis`, `metrics.compare`,
  `metrics.top_anomalies` (median and MAD robust z, L1 change point), `changes.recent` (change
  times as intervals), `topology.graph`, `topology.neighbors`, `topology.blast_radius`, and a
  `status.upstream` stub. New dependency: `python-ulid`.
- Logs and traces tools and redaction v2 (M1 slice 4): `logs.templates` and
  `logs.new_templates` (Drain3, order-independent), `logs.search`, `traces.error_hotspots` (error
  origins), `traces.latency_breakdown` (self-time shares against a baseline) and `traces.get`
  (at most 60 spans, error paths first). Untrusted text appears only as JSON strings inside a data
  block. Redaction is versioned: version 2 adds card numbers (issuer digit, card length, Luhn),
  sensitive attribute keys (after NFKC), percent-encoded addresses, JSON-escaped values and
  high-entropy tokens; evidence replays with the version it recorded, and search text that
  redaction would change is refused. Every redaction rule runs in linear time (the M0 `key=value`
  and e-mail expressions were cubic and quadratic; same output). Trace tools survive cyclic and
  duplicated span ids. Faultline's own logs redact e-mails, namedtuples and other objects and never
  raise. New dependency: `drain3` (pinned).
- Redaction measurement with intervals: `faultline.evals.stats.wilson_interval`, and a generated
  redaction corpus of 4,200 positives (21 categories) and 5,290 negatives; every rate in
  docs/RESULTS.md carries its 95 percent Wilson interval (EVALS section 4 amended).
- Evidence ledger (M1 slice 5): an append-only `evidence` table in Postgres (Alembic migration,
  format and consistency constraints, triggers refusing UPDATE, DELETE and TRUNCATE even in
  replica mode, a server-stamped `recorded_at`), an application role `faultline_app` limited to
  SELECT and INSERT, full results in a content-addressed store checked on every read and safe
  under concurrent writers, `PostgresEvidenceSink`, and the CLI commands
  `faultline tools list`, `tools call`, `evidence show`, `evidence replay` and `db upgrade`.
  `make test-int` runs integration tests in a throwaway database; CI runs them against Postgres.
  New dependencies: `sqlalchemy[asyncio]`, `alembic`, `psycopg[binary]`.
- Redaction version 3 (current): whole PEM private key blocks (END only right after a body,
  linear scan), the `glpat-` prefix, and a context signal (a secret-named word, a key name or
  prefix, a value position) instead of the entropy threshold alone; base64 digests kept.
  Pre-registered and measured once against version 2 on a held-out corpus (docs/RESULTS.md):
  targeted leaks go to 0 of 200 except 1 short token, context-free random tokens are unchanged
  (49 of 200, 24.5 percent, 95 percent Wilson 19.1 to 30.9), and 81 of 330 identifiers written
  after `password` or `api key` are now masked (24.5 percent, 20.2 to 29.5). Exact McNemar
  with Holm correction in `faultline.evals.stats`.

### Changed
- Tool and action parameters are typed per tool and per action (ADR 0003, M1 slice 1):
  `faultline.domain.calls` defines one closed model for each of the 14 v1 tools (SPEC 6.4.1 without
  `knowledge.*` and `code.*`) and each of the 5 remediation actions, joined in the discriminated
  unions `ToolCall` and `ActionCall`. `QuerySpec.call`, `PlannedTest.call` and
  `RemediationProposal.call` replace the open `params` dicts; `tool`, `action` and `target` remain
  as properties. A query window must cover the windows of its call, and a replay query must name
  its snapshot. `Evidence` gains `redaction_version`.
- The Anthropic provider always sends structured outputs: every `const` goes as a one-value `enum`
  (the SDK would turn it into description text), and an output schema with an open map or an
  untyped value raises `OutputSchemaUnsupported` before anything is sent, instead of going out
  unconstrained. The prompt loader rejects such output models at load. The OpenAI-compatible
  provider refuses them too and reports `constrained=False`, since its schema is not strict.
- Remediation proposals can no longer set `requires_approval` to false; rollback change ids cannot
  start with `-`; query text refuses control and format characters; call windows span at most
  24 hours; snapshot and runbook ids cannot contain a path.

### Fixed
- Tool layer hardening after the slice 3 security review: names from telemetry are quoted unless
  they look like names, so they cannot inject digest lines; non-finite statistics become `None`
  and unexpected handler failures become `error` evidence; change points are bounded in cost and
  scoring runs off the event loop; `Evidence.outcome` marks failure rows, which no longer replay;
  the result cache is bounded and keyed by backend identity; `status.upstream` passes its fixed
  URL; failure reasons are quoted; unavailable results are retried.
- Replay hardening after the slice 2 security review: snapshot files are read once through
  descriptors that follow no symbolic link, size-capped, and hashed and parsed from the same bytes,
  so a file swapped after verification is never used; DuckDB is locked at connect time with memory,
  thread and row caps and reads only verified in-memory tables; Parquet schemas must match exactly;
  load and row errors become `SnapshotError` without file content; timestamp parsers reject any
  hostile input with `TimestampError`.
- The OpenSearch health check of the demo gets a 120 s start period in the overlay. Upstream
  allows about 60 s, and OpenSearch took 92 s to start on the ARM64 WSL VM, so `make demo-up`
  failed although OpenSearch came up green.
