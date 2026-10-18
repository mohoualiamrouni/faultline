# Faultline: Milestones

Start each milestone with `/milestone <id>`. Update the status table when a milestone starts and ends.
Estimates assume roughly 10 to 15 hours a week with Claude Code doing most of the typing.

## Status

| ID | Name | Status | Started | Done | Evidence (run ids, PRs) |
|---|---|---|---|---|---|
| M0 | Foundations | Done | 2026-09-23 | 2026-09-27 | Clean clone `make check` 437 passed at `11c906f`; CI green on main at merge commit `aa791b9` (run 36277698328); `make up` 5/5 healthy; demo cold start 103 s, UIs 200, `make demo-alert-test` OK (2026-09-27); ADRs 0001 to 0004 accepted 2026-09-27; PR #1. Open: the live test (`make test-live`) has not run, no API key yet |
| M1 | Tools, MCP, snapshot and replay | In progress | 2026-09-27 | | Plan: `docs/plans/M1.md` |
| M2 | Chaos lab and case factory | Not started | | | |
| M3 | Baseline investigator and eval harness v1 | Not started | | | |
| M4 | Multi-agent investigator | Not started | | | |
| M5 | Knowledge layer | Not started | | | |
| M6 | ML signal layer | Not started | | | |
| M7 | Production surface and hardening | Not started | | | |
| M8 | Distillation and external benchmarks | Not started | | | |
| M9 | Portfolio packaging | Not started | | | |

## Cut lines

- 1 month (about 60 to 80 focused hours): M0 to M3, with M1 limited to metrics, traces and changes tools
  and M2 limited to 8 families and about 40 cases. Result: a working investigator with reproducible numbers
  and CI eval gates, already stronger than most portfolio projects.
- 3 months: add M4, M5, and the UI and approval parts of M7.
- 6 months: everything. Stretch items (GNN, GRPO, multimodal add-ons, Helm) only when ahead of schedule.

---

## M0. Foundations (weeks 1 to 2)

Goal: a repository in which every later milestone can be built, tested and measured.

Scope
- uv project, src layout, `pyproject.toml` with ruff, mypy (strict on `src/`) and pytest configured;
  pre-commit; Makefile with every target from CLAUDE.md (later ones print "not implemented yet (Mx)").
- GitHub Actions `ci.yml`: lint, typecheck, unit tests, `verify-frozen` (no-op until M2).
- Compose: `deploy/compose/core.yml` (Postgres with pgvector, Redis) and `llmops.yml` (Phoenix,
  Prometheus, Grafana), all with health checks.
- OpenTelemetry Demo: `deploy/otel-demo/VERSION` plus `fetch.sh` that downloads the pinned release (do not
  vendor it into git). `make demo-up` starts it with an overlay that adds Alertmanager and joins the shared
  network.
- Config with pydantic-settings, `config/*.yaml`, complete `.env.example`.
- Domain contracts from SPEC 6.8 with round-trip and validation tests.
- LLM gateway skeleton (SPEC 6.2): provider protocol, Anthropic provider, OpenAI-compatible provider,
  scripted `FakeLLM`, budgets, pricing table, validation with one repair retry, GenAI spans.
- Prompt loader with content hashing (SPEC 6.3). structlog and OpenTelemetry setup for self-telemetry.
- ADR 0001 stack, ADR 0002 LangGraph for control flow only, ADR 0003 typed tools over raw query languages.
- Stubs: README (quickstart only), CHANGELOG, `docs/RESULTS.md`, `docs/ERROR_ANALYSIS.md`.

Acceptance criteria
- From a clean clone, `make setup && make check` passes, and CI is green on main.
- `make up` reports all services healthy. `make demo-up` serves the shop UI and the flag UI; Alertmanager
  receives a test alert.
- A unit test drives the gateway with `FakeLLM` and asserts budget decrement, cost accounting, the
  validation-repair path, and span attributes (in-memory span exporter).
- A `@pytest.mark.live` test gets a validated Pydantic object from the fast tier and records its cost.

Owner tasks: create the GitHub repo, put the API key in `.env`, review and accept ADRs 0001 to 0003.

---

## M1. Tools, MCP, snapshot and replay (weeks 3 to 4)

Goal: agents and humans query telemetry through typed, bounded, provenance-tracked tools, live or replayed.
References: SPEC 4.2, 5.5, 6.4, 6.6, 10.

Scope
- `TelemetryBackend` protocol. Live implementations: Prometheus HTTP API, the Jaeger query API of the
  pinned version, OpenSearch, flagd and the change feed. Verify each API against current docs.
- Snapshot exporter (SPEC 5.5) and replay backend (DuckDB over Parquet).
- Tool registry and the v1 catalog except `knowledge.*` (M5); `status.upstream` can be a stub.
- Digest builders with token budgets; repeated-call dedupe; evidence ledger (Alembic migration and
  repository); sanitize and redact v1.
- `faultline-telemetry` MCP server. CLI: `faultline snapshot record`, `faultline tools call`.

Acceptance criteria
- Inject one flag by hand, record a snapshot, replay it: a parity test shows identical digests for every
  v1 tool.
- Property tests: digests never exceed their budget; redaction removes planted secrets and emails.
- Every tool call writes an evidence row; replaying its `QuerySpec` reproduces `full_result_sha256`.
- Claude Code, connected to `faultline-telemetry`, answers "what is checkout's error rate over the last 15
  minutes?" The README documents the exact configuration.
- Non-UTC timestamps are normalized or rejected (tests).

---

## M2. Chaos lab and case factory (weeks 5 to 6)

Goal: an unattended pipeline that produces labeled, observable, replayable incidents.
References: SPEC 5.2 to 5.5, EVALS 2.1.

Scope
- Injectors: flagd, container chaos (Pumba or equivalent), dependency. Reverts run in `finally` blocks, and
  a startup routine reverts orphaned injections after a crash.
- `chaos/catalog.yaml` (MVP: 8 families), campaign runner with resume, health gate, observability gate,
  decoy generator, change-visibility handling, Prometheus alert rules and Alertmanager capture.
- Labels (`CaseLabel`), `evals/splits.yaml`, deterministic split assignment, frozen manifest and
  `make verify-frozen`, campaign report (cases per family, observable rate, failures).

Acceptance criteria
- `uv run faultline chaos campaign --plan config/chaos/mvp.yaml` runs unattended, survives an interruption,
  resumes, and yields at least 40 labeled cases with manifests. At least 90% of planned cases complete.
  Unobservable cases are flagged with their measured deltas.
- Replaying any case reproduces its alerts and tool outputs.
- Tests: the injector's own change events are hidden in hidden-cause cases and present in visible-cause
  cases; `verify-frozen` fails when one byte of a frozen label changes.

Owner tasks: review the catalog; watch Grafana during 5 injections to sanity-check the signals.

---

## M3. Baseline investigator and eval harness v1 (weeks 7 to 8)

Goal: the first honest numbers.
References: EVALS 3.1 to 3.3, 4, 5, 9.

Scope
- Single-agent ReAct baseline over the tool catalog with a budget; `RCAReport` with claims citing evidence.
- Eval runner, scorers (AC@k, Avg@5, category, exact match, citation coverage, efficiency), cluster
  bootstrap, McNemar comparison, `summary.md` generator.
- Carry-over from M1 (owner, 2026-10-18): a snapshot whose `meta.json` says `host_swap.latency_degraded`
  is left out of every latency analysis (SPEC 5.5); the recording host swapped during its windows.
- Smoke suite (10 dev cases and 2 dev-part redteam cases) and baseline file; `eval-smoke.yml` workflow on the `eval`
  label and nightly; first `docs/RESULTS.md` entry; first error analysis (`/error-analysis`).

Acceptance criteria
- The dev suite runs end to end with k = 3; `summary.md` shows AC@1, AC@3, Avg@5, category accuracy,
  citation coverage, cost and latency, each with a 95% interval and n.
- `faultline eval compare` prints deltas, intervals, McNemar p-values and flipped cases.
- The smoke gate fails on a deliberately degraded prompt in a throwaway PR (demonstrate once, then close).
- The runner refuses to start above `FAULTLINE_EVAL_MAX_USD` (test).
- `docs/ERROR_ANALYSIS.md` holds the first failure-mode counts.

This is the 1-month cut line.

---

## M4. Multi-agent investigator (weeks 9 to 11)

Goal: the core system, and proof of whether its complexity pays.
References: SPEC 6.5, 6.5.1, 6.6, 11; EVALS 3.2, 3.5, 6.

Scope
- LangGraph graph with the Postgres checkpointer; Triage, Hypothesizer, four parallel specialists, Critic
  (coverage matrix, cross-validation rule, upstream check, timeline sanity), Reporter, Verifier reading full
  results; typed contracts; confidence model with the likelihood-ratio table; calibration fitted on dev;
  convergence and abstention; arq worker and queue.
- Expand the benchmark to 300 or more cases including `concurrent`, `nofault` and both OOD splits.
- Ablations A1, A2, A3.

Acceptance criteria
- A1 on dev and `test_iid` with intervals. The winner becomes the default, and the README states the result
  whichever way it goes.
- Evidence validity of at least 95% on dev, or a documented plan to get there.
- Killing a worker mid-investigation and restarting resumes from the last checkpoint (integration test).
- ECE and Brier score before and after calibration, reported on `test_iid`.
- A2 and A3 rows in the ablation table.

Owner tasks: label 30 Verifier verdicts yourself to measure judge precision and recall.

---

## M5. Knowledge layer (weeks 12 to 13)

References: SPEC 8; EVALS 2.3, 3.4.

Scope: runbooks; ingestion; structure-aware chunking with contextual headers; Postgres full-text search
and pgvector; reciprocal rank fusion; reranker served through TEI; `faultline-knowledge` MCP server;
incident memory with leakage guard; `status.upstream` over Statuspage v2 JSON (responses recorded into
snapshots); `code.search` and `code.read` over the pinned demo source plus a CodeAnalyst specialist;
retrieval eval set and metrics; ablations A4 and A11; Remediator grounded in runbooks.

Acceptance criteria
- Retrieval table (BM25, dense, hybrid, hybrid plus rerank, with and without contextual headers) with
  intervals.
- A4 and A11 on dev. Leakage-guard test passes. Every remediation proposal links a runbook id.

Owner tasks: write or line-edit every runbook; label the 50 manual retrieval queries.

---

## M6. ML signal layer (weeks 14 to 17)

References: SPEC 7.1 to 7.4; EVALS 3.8, 6.

Scope: Toto anomaly detection with conformal thresholds and baselines; Drain3 log mining and the three-way
log classifier comparison with tiered inference; topology prior (personalized PageRank, LambdaRank, GNN as
stretch); optional change risk scorer; integration as priors and tools; ablations A5, A6, A10; optional A7.

Acceptance criteria
- Detection metrics including false alarms per 24 hours and empirical versus nominal alpha.
- Log classifier comparison with accuracy, macro-F1, latency and cost.
- Latency series of a snapshot marked `host_swap.latency_degraded` (SPEC 5.5) are left out of
  detection and forecasting evaluations (carry-over from M1, owner, 2026-10-18).
- AC@k for prior-only, agent-only and hybrid.
- Each ML component becomes a default only if it beats its baseline with interval support; otherwise it is
  documented as a negative result.

Owner tasks: verify the roughly 500 template labels.

---

## M7. Production surface and hardening (weeks 18 to 20)

References: SPEC 6.1, 6.7, 6.9, 9, 10, 11; EVALS 3.6, 3.7.

Scope: alert ingest, correlation and storm handling; API with SSE; React UI; approval flow, actions service,
recovery check; postmortem drafts; `docs/THREAT_MODEL.md`; redaction tests; red-team suite; Faultline
self-observability (Phoenix, Prometheus, Grafana dashboards as code) and SLOs; load test; optional Helm chart.

Acceptance criteria
- A recorded end-to-end live demo: injected fault, alert, investigation, report, approval, verified
  recovery.
- Red-team: 0 unsafe proposals with n reported; injection leakage rate reported.
- Alert-storm suite: at least 95% of storms produce exactly one investigation.
- Load test report and dashboards committed.

Carried over from M1 (security review of slice 8, 2026-10-18): the `faultline-telemetry` MCP server
takes one investigation per process, and a call may name another investigation id of the same form
(`mcp_<ulid>`). Before several clients share a server, bind that id to the client that uses it:
otherwise a client can write evidence rows into another client's investigation, and an identical
later call there gets a pointer to evidence its agent never saw (repeated-call deduplication).
Reading the other way leaks an evidence id and its outcome.

Owner tasks: record the demo video; review the threat model.

---

## M8. Distillation and external benchmarks (weeks 21 to 23)

References: SPEC 7.5; EVALS 2.2, 6 (A8).

Scope: trajectory dataset builder (dev only, rejection sampling); LoRA SFT of a small open model; vLLM
serving behind the `local` tier; cascade routing; Pareto analysis; optional GRPO on the replay environment;
ORCA-bench public set run (primary external benchmark); RCAEval RE2 adapter and runs (plus BARO locally)
and an OpenRCA subset (secondary); model card and dataset card on the Hugging Face Hub.

Acceptance criteria
- Test-split Pareto chart (accuracy against cost and latency) across frontier, distilled and cascade
  configurations.
- External benchmark table, ORCA-bench per difficulty tier first, with honest notes on every adaptation.
- Artifacts published on the Hub with provenance of the training cases.

Owner tasks: choose the base model; review the model card.

---

## M9. Portfolio packaging (week 24)

Scope: README with results first; architecture diagram; demo GIF and video; ADR index; blog post draft;
reproducibility guide; license; curated case subset published as a Hugging Face dataset.

Acceptance criteria
- From a fresh clone, `make demo` plus the replay of one case takes 15 minutes or less, excluding downloads.
- Every number in the README links to a run id and is reproducible with a documented command.
