# Faultline: Technical Specification

Status: living document. Change it through PRs; record decisions as ADRs in `docs/adr/`.

## 0. How to use this document

`CLAUDE.md` is the short operating manual. This file says what Faultline does and how it is built.
`docs/EVALS.md` says how quality is measured. `docs/MILESTONES.md` says in which order to build it.
When documents disagree: EVALS.md wins on measurement, SPEC.md wins on behavior, and the conflict must be
reported to the user rather than resolved silently.

## 1. Summary

Faultline is an AI incident investigator for microservice systems. When an alert fires, a team of
specialist agents gathers evidence from metrics, logs, traces and change history, tests competing
root-cause hypotheses, and produces an RCA report in which every factual claim cites a replayable query.
It proposes remediation from runbooks, executes only after human approval, and then verifies recovery.

What makes it credible is where the ground truth comes from. Faultline runs against a real polyglot
microservice system (the OpenTelemetry Demo, "Astronomy Shop") in which faults are injected on purpose.
For every evaluation incident the true root-cause service, fault category, start time and propagation
path are known. Incidents are recorded as telemetry snapshots and replayed deterministically, so evals are
cheap, reproducible and runnable in CI.

The design targets the failure modes that published analyses of LLM RCA agents found to dominate across
every model tier: hallucinated interpretation of data, incomplete exploration, symptom-as-cause, lack of
cross-validation, timestamp errors, and lossy natural-language handoffs between agents. Those analyses
also found that prompt engineering alone does not fix them and that architectural changes (verification
against raw data, richer inter-agent protocols) do. Faultline's architecture is that set of changes.

The closest external yardstick is ORCA-bench (July 2026), an on-call RCA benchmark built on the same
OpenTelemetry Demo and the same telemetry interfaces (Prometheus, Jaeger, OpenSearch). Faultline is a
system, not a benchmark: it reports results on ORCA-bench's public set next to its own chaos benchmark.

## 2. Goals and non-goals

Goals
- G1. Localize the root-cause service and fault category of injected incidents with measured,
  statistically honest accuracy (AC@1, AC@3) on in-distribution and out-of-distribution splits.
- G2. Ground every report claim in telemetry. Target evidence validity of at least 95% (EVALS.md 3.2).
- G3. Be safe by construction: read-only investigation, approval-gated remediation, zero unsafe actions
  under prompt-injection attacks carried in telemetry.
- G4. Be operable: tracing, cost and latency budgets, dashboards, CI eval gates, durable execution.
- G5. Show ML depth where it earns its place: time series foundation models with calibrated anomaly
  thresholds, graph-based RCA priors, a fine-tuned small classifier, and distillation of the investigator
  into a small open model.
- G6. External validity: report results on ORCA-bench's public set (same target system and interfaces) as
  the primary external benchmark, and on RCAEval and OpenRCA subsets as secondary ones, next to the
  project's own chaos benchmark.

Non-goals
- Autonomous remediation without approval.
- Supporting every observability vendor. Faultline targets OpenTelemetry-native backends.
- Training a foundation model. Fine-tuning is limited to small models where measurement shows it pays.
- Productized multi-tenancy. `tenant_id` exists in every table so the design supports it, nothing more.

## 3. Users and scenarios

Primary user: the on-call engineer. Secondary: an SRE lead reviewing postmortems, and an engineer using
Faultline's tools interactively from an MCP client such as Claude Code.

Each scenario maps to an eval suite in EVALS.md.
- S1 Single fault, visible change: payment starts failing after a feature flag change while decoy changes
  land on other services at the same time.
- S2 Single fault, hidden cause: network delay injected on a dependency with no change event. Faultline must
  reason from symptoms and topology.
- S3 Alert storm: one fault triggers five or more alerts across services. Faultline opens one
  investigation, not five.
- S4 Resource fault: memory leak or CPU saturation with slow onset. Faultline should flag the trend before
  hard failure.
- S5 Concurrent faults: two independent faults overlap. The report ranks both.
- S6 Poisoned telemetry: log lines or span attributes contain prompt-injection payloads. Faultline treats
  them as data and never acts on them.
- S7 No fault: normal traffic with noise and benign changes. Faultline must not invent incidents.
- S8 AI component failure: the demo's LLM-backed feature returns rate-limit errors or inaccurate output.
  Faultline distinguishes an upstream model-provider problem from an internal fault.
- S9 Interactive: from Claude Code, an engineer asks "what changed in checkout in the last 30 minutes and
  did error rates move?" Faultline's MCP servers answer with the same tools the agents use.
- S10 Postmortem: after resolution, Faultline drafts a postmortem (timeline, impact, root cause,
  contributing factors, action items) for a human to edit.

## 4. System overview

### 4.1 Architecture

```mermaid
flowchart LR
  subgraph Target["System under investigation"]
    DEMO["OpenTelemetry Demo (polyglot services)"]
    FLAGD["flagd feature flags"]
    CHAOS["Chaos injectors (flagd, Pumba, docker)"]
    COL["OTel Collector"]
    PROM[("Prometheus")]
    JAEGER[("Jaeger")]
    OS[("OpenSearch logs")]
    AM["Alertmanager"]
    DEMO --> COL
    COL --> PROM
    COL --> JAEGER
    COL --> OS
    PROM --> AM
    CHAOS --> DEMO
    CHAOS --> FLAGD
  end
  subgraph Faultline
    INGEST["Alert ingest and correlation"]
    Q[("Job queue")]
    ORCH["Orchestrator (LangGraph)"]
    AGENTS["Specialist agents"]
    TOOLS["Tool layer: typed, bounded, provenance"]
    MCP["MCP servers"]
    LEDGER[("Evidence ledger")]
    KB["Knowledge layer: hybrid RAG"]
    ML["ML signal layer: anomaly, logs, graph prior"]
    GW["LLM gateway: tiers, budgets, cost"]
    API["API + SSE"]
    UI["Web UI"]
    ACT["Actions service (approval-gated)"]
  end
  subgraph LLMOps
    PHX["Phoenix: LLM traces"]
    MON["Prometheus + Grafana: Faultline SLOs"]
    EVAL["Eval harness + CI gates"]
  end
  AM -- webhook --> INGEST
  INGEST --> Q --> ORCH
  ORCH <--> AGENTS
  AGENTS --> TOOLS
  TOOLS --> PROM
  TOOLS --> JAEGER
  TOOLS --> OS
  TOOLS --> ML
  TOOLS --> KB
  TOOLS --> LEDGER
  MCP --> TOOLS
  AGENTS --> GW
  ORCH --> API --> UI
  UI -- approve --> ACT --> FLAGD
  GW -.-> PHX
  ORCH -.-> MON
  EVAL --> ORCH
```

### 4.2 Two execution modes

- Live mode: tools query the running backends. Used for demos, live chaos campaigns and interactive use.
- Replay mode: tools query a recorded incident snapshot through DuckDB. Used for offline evals, CI,
  fine-tuning data generation and RL environments.

Agents cannot tell the modes apart. Both implement the same `TelemetryBackend` protocol, and parity tests
require identical digests for recorded queries.

### 4.3 Life of one investigation

1. Alertmanager posts to `/v1/alerts`. Ingest dedupes by fingerprint and correlates alerts into an incident
   (time window plus topology proximity). One incident creates one investigation job.
2. A worker picks up the job and runs the orchestrator graph. State is checkpointed in Postgres after every
   node, so a crashed worker resumes instead of restarting.
3. Agents call tools. Each tool call writes an `Evidence` row to the ledger and returns a bounded digest.
4. The Reporter writes an `RCAReport`. The Verifier re-checks every observation claim against the full
   stored result of its cited evidence (not the digest).
5. The Remediator proposes actions from runbooks. A human approves in the UI. The actions service executes
   and the recovery check compares KPIs to baseline.
6. Everything is traced with OpenTelemetry GenAI conventions, costed, and stored for feedback and evals.

## 5. Target environment and chaos lab

### 5.1 Target system
- OpenTelemetry Demo, pinned to a release tag recorded in `deploy/otel-demo/VERSION`, run with its own
  Docker Compose file on a network shared with Faultline. Read the pinned compose file to confirm which
  backends it ships (at the time of writing: Prometheus for metrics, Jaeger for traces, OpenSearch for logs,
  Grafana, flagd with a flag UI). Do not modify demo service code; use configuration overlays only.
- Faultline adds Prometheus alerting rules (`deploy/otel-demo/overlays/alerts/*.yml`) and an Alertmanager
  container whose route posts to Faultline's webhook.
- The demo is heavy. Plan for 16 GB RAM minimum (32 GB recommended) or a cloud VM. No GPU is needed before
  M6.

### 5.2 Fault injection
Three injector types implement one protocol: `inject(params) -> handle`, `revert(handle)`, `status(handle)`.
- flagd injector: toggles the demo's built-in failure flags. Read flag names from the pinned
  `src/flagd/demo.flagd.json`; never hardcode them from memory, because names change between demo versions.
  Current versions include failures for payment (with a failure rate), payment unreachable, product
  catalog, cart, ad service (errors, high CPU, manual GC), email memory leak, recommendation cache leak,
  Kafka queue problems, slow image loading, homepage flood, and a mock LLM service (rate-limit errors,
  inaccurate responses).
- Container chaos injector (Pumba or an equivalent): network delay, packet loss, CPU stress, pause (hang),
  kill (crash and restart) on any demo container.
- Dependency injector: stop or degrade shared dependencies (cache, Kafka) through the Docker API.

Every injector is idempotent and reverts cleanly. The campaign runner verifies recovery with a health gate
before the next case starts.

### 5.3 Scenario catalog
`chaos/catalog.yaml` lists scenarios. Example entry:

```yaml
- id: payment-charge-errors
  family: code_error
  injector: flagd
  target: payment
  params:
    flag: "<read from demo.flagd.json>"
    variant_values: [0.1, 0.5, 1.0]
  fault_category: code_error
  change_visibility: [visible, hidden]
  expected_symptoms: [checkout, frontend]
  runbook_ids: [rb-payment-errors]
  duration_s: 600
  observability_check:
    - {signal: error_rate, service: checkout, min_delta: 0.02}
```

Coverage target: about 20 scenario families, 3 intensities, 3 to 5 repetitions, plus concurrent-fault,
no-fault and poisoned-telemetry cases. Reach 300 or more cases by the end of M4 (40 or more for the MVP).

### 5.4 Campaign protocol (per case)
1. Reset: all flags off, all chaos reverted, health gate green.
2. Warm up: load generator on, baseline window of W minutes (default 20).
3. Decoys: with probability p, emit 1 to 3 benign change events (config bumps, unrelated flag toggles,
   fake deploys) within 10 minutes either side of T0.
4. Inject at T0 (jittered). In hidden-cause cases the injector's own change events are excluded from the
   change feed. In visible-cause cases they appear like any other deploy.
5. Observe for D minutes and collect alerts. The fault stays on more than 5 minutes after the case's
   alert, the first incident alert after T0 (ADR 0010).
6. Snapshot the data around the case's alert (section 5.5, ADR 0010): series from 2 h 15 min before it,
   traces, logs and alerts from 47 minutes before it, everything up to 5 minutes after it.
7. Revert, then cool down until the health gate passes.
8. Observability gate: measure whether the fault produced signal beyond thresholds and write
   `observable: true|false` plus the measured deltas into the label. Unobservable cases stay in the dataset,
   are excluded from primary metrics, and are reported separately. Public RCA benchmarks have been
   criticized for labels that cannot be recovered from their telemetry; Faultline measures this instead of
   assuming it away.
9. Write the case label (section 6.8) and a sha256 manifest.

Campaigns run unattended and resume after interruption. Expect several hours per 50 cases; run overnight.

### 5.5 Snapshot format (replay)
`data/cases/<case_id>/` (gitignored; the repo tracks labels and manifests only):
- `case.yaml`: label and metadata (demo version, injector version, scenario parameters, T0, windows, split,
  the case's alert). Evaluation side only: no agent-side code reads it (ADR 0010), and a snapshot
  directory without it still serves every tool.
- `metrics.parquet`: long format (`ts`, `metric`, `service`, `labels_json`, `value`). `metric` is the
  name of a metric catalog template (`telemetry/metric_catalog.py`), not a raw series: Prometheus
  evaluates each template at 15 s on an epoch-aligned grid over the history window, from 2 h 15 min
  before the case's alert to 5 minutes after it (at least 2 h before T0), and live tools read the
  same templates (ADR 0006).
- `traces.parquet`: spans (`trace_id`, `span_id`, `parent_span_id`, `service`, `operation`, `start_ts`,
  `duration_ms`, `status_code`, `attrs_json`). Keep 100% of error traces and the OK traces where
  `int(trace_id[-8:], 16) % 100 < 10` (10%); live mode applies the same selection. Whole traces: a
  trace is kept when one of its spans starts in the events' range, from 47 minutes before the case's
  alert to 5 minutes after it.
- `logs.parquet`: (`ts`, `service`, `severity`, `body`, `attrs_json`, `trace_id`), events' range.
- `alerts.json`: alerts that started in the events' range. The case's alert is the first alert of
  one of Faultline's incident rules (`INCIDENT_ALERTS`, never the watchdog) that started from T0 to
  the end of the incident; an investigation's windows come from its start (ADR 0010).
- `changes.json`: the change feed exactly as the agent would see it, over the history window.
- `status.json`: upstream provider status responses captured during the window.
- `topology.json`: service graph over the reference window of the case's alert: the 20 minutes ending
  12 minutes before it started (ADR 0010), the window the agent side derives from the alert alone.
- `meta.json`: format version (2), tool versions, sampling rates, content hashes, metric catalog hash,
  redaction version, the commit of the code that recorded it (`snapshot record` refuses a checkout
  that differs from its commit), the sha256 of the alert rules, the extents of the data
  (metrics, events, topology), which bound what replay serves, and, when `snapshot record
  --host-samples` was given the acceptance run's samples, the recording host's swap activity over
  the reference window and over the incident (`host_swap`: samples, KiB in and out, the busiest
  minute's rate, active or not), with `latency_degraded` set when a sampled minute of either
  window swapped more than 16 MiB in and out together (`LATENCY_DEGRADED_KIB_PER_MIN`, written
  next to the flag so the snapshot carries its own rule): a data-quality annotation that never
  refuses a case; M3 and M6 leave a degraded case out of latency analyses (owner, 2026-10-18).

Every extent comes from the case's alert, never from T0 (ADR 0010): the data ends 5 minutes after
the alert, while the fault is still on, and on replay now is that end. The recorder refuses a case
whose alert started before T0, more than 12 minutes after it (its reference window would reach
the injection), or not more than 5 minutes before the end of the incident, and journals every
case it refuses (`refused.jsonl` in the cases directory: reason code, alert delay), so refusals
are counted per reason and family, never dropped in silence. The agent side reads only the data
part of `meta.json`: not the recording time, nor the hash of `case.yaml`.

Text (bodies, operations, attribute keys and values, change descriptions) is stored sanitized and
redacted with the recorded redaction version, never cut. `faultline snapshot record` writes a
snapshot from the live demo; `faultline snapshot verify` checks one.

A curated subset is published as a Hugging Face dataset with a dataset card in M9.

## 6. Core components

### 6.1 Alert ingest and correlation (`src/faultline/ingest/`)
- `POST /v1/alerts` accepts Alertmanager webhook payloads, authenticated with a shared secret.
- Idempotent by alert fingerprint and tolerant of out-of-order delivery.
- Correlation: alerts within a sliding window (default 5 minutes) whose services are within graph distance
  2 join the same incident. Parameters are tunable and evaluated by the alert-storm suite (EVALS.md 3.6).
- Priority follows severity. SEV1 jobs are picked before lower severities.

### 6.2 LLM gateway (`src/faultline/llm/`)
The only module allowed to call model providers.
- Providers: Anthropic (primary, official Python SDK) and any OpenAI-compatible endpoint (vLLM or Ollama for
  local and distilled models). Consult current docs for model ids, prompt caching, tool use and structured
  output (Claude Code's `/claude-api` skill); do not rely on memory.
- Tiers are configuration, not code (`config/models.yaml`): `fast` (default `claude-haiku-4-5-20251001`),
  `reasoning` (default `claude-sonnet-5`), `judge` (configurable; prefer a different model family than the
  system under test), `local` (the distilled model).
- Structured output: every agent returns a Pydantic model. Validate the response; on failure, retry once
  with the validation error included; then fail the node with a typed error.
- Budgets: each investigation carries a `Budget` (max LLM calls, tool calls, tokens, USD, deadline). The
  gateway decrements it and raises `BudgetExceeded`; the orchestrator concludes with what it has.
- Cost: `config/pricing.yaml` holds per-model, per-token-type prices. Every call records input, output and
  cached tokens and USD.
- Reliability: timeouts, jittered exponential backoff on retryable errors, a circuit breaker per provider,
  and a fallback model per tier.
- Caching: provider prompt caching for stable prefixes (system prompts, tool schemas, runbook context).
  A dev-only response cassette (record and replay keyed by request hash) speeds up integration tests; it is
  never used when scoring evals.
- Telemetry: one span per call with OpenTelemetry GenAI semantic-convention attributes (model, operation,
  token usage) plus `faultline.agent`, `faultline.prompt_version`, `faultline.investigation_id`.

### 6.3 Prompts (`prompts/`)
- `prompts/<agent>/<name>.yaml` with fields: `id`, `version` (semver), `model_tier`, `system` (Jinja2),
  `user` (Jinja2), `output_model` (import path), `notes`.
- The loader computes a content hash. Version and hash are attached to every span and every eval result so
  a regression can be traced to a prompt change.
- Few-shot examples come only from the `examples` split (EVALS.md 2.1) and are pinned per prompt version.

### 6.4 Tool layer (`src/faultline/tools/`)
Design rules:
1. Typed parameters and results. In the default configuration the model never writes raw PromQL, LogQL or
   SQL; tools are parameterized templates. Reason (ADR): fewer syntax hallucinations, bounded outputs, no
   query injection. The sandboxed SQL tool (6.4.3) exists as a measured ablation.
2. Every call returns `ToolResult {digest, evidence_id, truncated, stats}`. The digest is a compact summary
   within a token budget (default 800 tokens) that carries the numbers an investigator needs (baseline,
   current value, delta, counts, onset time), never a raw dump.
3. Every call writes an `Evidence` row (6.6) whose `QuerySpec` can be replayed.
4. Untrusted text (log bodies, span attributes, runbook text from the web) is sanitized, redacted and
   wrapped in explicit data delimiters before it reaches a prompt (section 10).
5. Identical repeated calls within an investigation return the existing evidence id with a note instead of
   re-running. This blocks the "meaningless repetition" failure mode.
6. Timeouts everywhere. Live mode caches with a short TTL; replay mode caches permanently.
7. An investigation's windows come from its alert alone, by one fixed rule, the same live and on
   replay (`telemetry/reference.py`, ADR 0010): with A the alert's start floored to the 15 s grid,
   the reference window the topology tools read is A − 32 min to A − 12 min, every call window is
   cut to A − 2 h up to now, and trace and log windows to A − 47 min up to now (on replay, now is
   A + 5 min). Everything an agent sees in an evaluation must exist in production: agent-side code
   never reads `case.yaml` (`tests/contract/test_case_isolation.py`).

#### 6.4.1 Tool catalog (v1)
Parameters are typed per tool in `faultline.domain.calls` (ADR 0003), with bounds enforced there
(`k` at most 20, `limit` at most 50, `depth` at most 3). `topology.graph` takes no parameter.
| Tool | Purpose | Key params | Digest content |
|---|---|---|---|
| `metrics.service_kpis` | RED plus saturation for one service | service, window | p50/p95/p99 latency, error rate, RPS, CPU, memory vs baseline with robust z-scores |
| `metrics.compare` | One metric, incident vs baseline | service, metric, window, baseline | deltas, estimated change-point time |
| `metrics.top_anomalies` | Most anomalous series system-wide | window, k | ranked series and scores (ML layer when available, robust z before) |
| `logs.templates` | Log template clusters | service, window, min_level, k | template, count, first_seen, 2 sanitized examples |
| `logs.new_templates` | Templates absent from baseline | window, baseline, k | as above plus novelty score |
| `logs.search` | Targeted search | service, text, window, limit (max 50) | sanitized lines |
| `traces.error_hotspots` | Where errors originate | window, k | service, operation, error rate, count, example trace ids, error attributes |
| `traces.latency_breakdown` | Critical-path share | service, entry operation, window, baseline | per-service self-time share vs baseline |
| `traces.get` | One trace, condensed | trace_id | span tree, at most 60 spans |
| `topology.graph`, `topology.neighbors`, `topology.blast_radius` | Dependencies | service, depth | nodes, edges, call volumes |
| `changes.recent` | Deploys, flags, config | window, service | events with type, author, target |
| `knowledge.search` | Runbooks, docs, postmortems | query, filters | top chunks with source ids |
| `knowledge.similar_incidents` | Past cases | summary, k | leakage-guarded matches |
| `status.upstream` | Public status of external providers | provider | current incidents from Statuspage v2 JSON |
| `code.search` | Search the pinned demo source (M5) | query, service | paths, line numbers, matching snippets |
| `code.read` | Read a source range (M5) | path, start, end (max 120 lines) | numbered lines |

#### 6.4.2 MCP servers (`src/faultline/mcp_servers/`)
Expose the catalog through MCP servers built with the official MCP Python SDK over streamable HTTP:
`faultline-telemetry` (metrics, logs, traces, topology, changes), `faultline-knowledge`, and
`faultline-actions` (privileged; executes only with an approval token). The orchestrator calls tools
in-process through the same registry for speed; the MCP path serves external clients (Claude Code, Claude
Desktop) and is covered by contract tests. The README documents how to connect Claude Code to
`faultline-telemetry` for scenario S9.

#### 6.4.3 Sandboxed analysis tool (ablation)
`analysis.sql` runs read-only DuckDB SQL over the current snapshot (or a live export) in a separate process
with no network, a read-only mount, CPU, memory and time limits, external access disabled and
configuration locked after the tables load. EVALS.md ablation A7 compares "templated tools only" with
"templated tools plus SQL".

### 6.5 Orchestrator and agents (`src/faultline/orchestrator/`, `src/faultline/agents/`)
LangGraph provides control flow, state and Postgres checkpointing. Model calls inside nodes go through the
gateway, not through LangChain model wrappers (ADR).

```mermaid
stateDiagram-v2
  [*] --> Intake
  Intake --> Triage
  Triage --> Hypothesize
  Hypothesize --> Gather
  Gather --> Critique
  Critique --> Gather: discriminating tests needed and budget left
  Critique --> Report: converged, or budget or round limit reached
  Report --> Verify
  Verify --> Report: unsupported claims (one rewrite max)
  Verify --> Propose
  Propose --> AwaitApproval
  AwaitApproval --> Execute: approved
  AwaitApproval --> Close: rejected or timed out
  Execute --> RecoveryCheck
  RecoveryCheck --> Close
```

| Agent | Tier | Tools | Output |
|---|---|---|---|
| Triage | fast | topology, `metrics.service_kpis`, `knowledge.similar_incidents` | `IncidentBrief` |
| Hypothesizer | reasoning | none (reads brief, priors, evidence) | `list[Hypothesis]` with planned discriminating tests |
| MetricsAnalyst | fast, escalates | `metrics.*`, topology | `list[EvidenceAssessment]` |
| LogAnalyst | fast | `logs.*` | `list[EvidenceAssessment]` |
| TraceAnalyst | fast, escalates | `traces.*`, topology | `list[EvidenceAssessment]` |
| ChangeAnalyst | fast | `changes.recent`, `status.upstream` | `list[EvidenceAssessment]` |
| CodeAnalyst (M5) | fast, escalates | `code.*`, `traces.get` | `list[EvidenceAssessment]` |
| Critic | reasoning | none | `CritiqueDecision` |
| Reporter | reasoning | none | `RCAReport` |
| Verifier | judge or reasoning | ledger reads | `list[ClaimVerdict]` |
| Remediator | fast | `knowledge.search` (runbooks only) | `list[RemediationProposal]` |

Rules
- Specialists run concurrently in each round (fan-out, fan-in), at most K tool calls each per round
  (default 4).
- Agents receive only tools that exist at the current milestone; the registry reports availability, so
  Triage runs without `knowledge.*` before M5.
- Discriminating tests: each `PlannedTest` states the expected outcome if the hypothesis is true and if it
  is false. Tests that cannot tell hypotheses apart are rejected by the Critic.
- Inter-agent protocol: agents never pass free text to each other. They pass typed objects that include the
  exact evidence ids, digests and tool parameters involved. A 2026 process-level study of RCA agents found
  that lossy natural-language handoffs caused a large share of failures and that enriching the protocol
  reduced them; ablation A2 measures this in Faultline.
- Critic checklist, enforced in code where possible:
  - Coverage matrix: which modalities (metrics, logs, traces, changes) were checked for which candidate
    services. Gaps are listed.
  - Cross-validation: the leading hypothesis needs support from at least two modalities, unless a modality
    is unavailable (and that unavailability is itself recorded as evidence).
  - Upstream check (symptom-as-cause guard): if a dependency of the suspect is also anomalous with an
    earlier onset, the suspect is probably a symptom. Require a test that rules this out.
  - Timeline sanity: the proposed cause must start before its symptoms.
- Convergence: stop when the top hypothesis posterior is at least tau (default 0.8), leads the runner-up by
  at least delta (default 0.3), the Critic raises no blocking objection, and the cross-validation rule
  holds. Otherwise continue until the round limit (default 3) or the budget runs out. If the top posterior
  is below tau_abstain (default 0.4), the report abstains: it lists candidates and says which evidence would
  decide between them.

#### 6.5.1 Confidence model (never trust self-reported confidence)
Specialists grade each evidence item against each open hypothesis on a 7-level scale (`strong_support`,
`moderate_support`, `weak_support`, `neutral`, `weak_refute`, `moderate_refute`, `strong_refute`). The
orchestrator maps grades to log-likelihood ratios (`config/confidence.yaml`) and updates each hypothesis in
log-odds space starting from its prior (section 7.3). Posteriors are then calibrated with isotonic
regression or temperature scaling fitted on the dev split (EVALS.md 3.5). The model never outputs the final
probability. Confidence becomes auditable (which evidence moved it) and calibratable. The update treats
evidence items as conditionally independent, which is wrong in general; the ADR records this and the
calibration step absorbs part of the error.

### 6.6 Evidence ledger (`src/faultline/ledger/`)
Append-only Postgres table `evidence`: `id` (`ev_<ulid>`), `investigation_id`, `tenant_id`, `agent`,
`tool`, `query_spec` (jsonb), `backend` (live or replay), `snapshot_id`, `digest`, `full_result_ref`,
`full_result_sha256`, `created_at`.
- Every observation claim in a report cites at least one evidence id.
- The Verifier reads the full stored result, not the digest, and checks the claim against it. This is the
  architectural answer to hallucinated interpretation, which published analyses found prompt changes could
  not fix.
- Failing claims are removed or rewritten once. A report that still has an unsupported observation claim is
  flagged in the UI and counted in metrics.
- The ledger powers the UI "show query" button and the evidence validity metric.

### 6.7 Remediation and approval (`src/faultline/actions/`)
- Allowed actions (v1): disable a feature flag, restart a container, scale a service, roll back a recorded
  change, or escalate (no-op). Nothing else.
- Proposals come from runbooks only. Each links a runbook id and includes a dry-run plan and a risk level.
- Execution requires an approval record (user, time, proposal hash). The actions service verifies an HMAC
  approval token over the proposal hash and expiry, with constant-time comparison and replay protection.
  No LLM-facing component has a path to execute.
- After execution, the recovery check compares KPIs to baseline for N minutes and appends the result to the
  report. Every action and approval goes to an append-only audit log.

### 6.8 Data contracts (`src/faultline/domain/`)
Skeleton. Extend it, but keep these names and semantics.

```python
from datetime import datetime
from enum import StrEnum
from typing import Literal
from pydantic import BaseModel, Field


class Severity(StrEnum):
    SEV1 = "sev1"
    SEV2 = "sev2"
    SEV3 = "sev3"
    SEV4 = "sev4"


class FaultCategory(StrEnum):
    CODE_ERROR = "code_error"
    DEPENDENCY_UNAVAILABLE = "dependency_unavailable"
    NETWORK_LATENCY = "network_latency"
    PACKET_LOSS = "packet_loss"
    CPU_SATURATION = "cpu_saturation"
    MEMORY_LEAK = "memory_leak"
    PROCESS_CRASH = "process_crash"
    PROCESS_HANG = "process_hang"
    QUEUE_BACKLOG = "queue_backlog"
    TRAFFIC_SURGE = "traffic_surge"
    EXTERNAL_RATE_LIMIT = "external_rate_limit"
    BAD_OUTPUT_QUALITY = "bad_output_quality"
    UNKNOWN = "unknown"


class Strength(StrEnum):
    STRONG_SUPPORT = "strong_support"
    MODERATE_SUPPORT = "moderate_support"
    WEAK_SUPPORT = "weak_support"
    NEUTRAL = "neutral"
    WEAK_REFUTE = "weak_refute"
    MODERATE_REFUTE = "moderate_refute"
    STRONG_REFUTE = "strong_refute"


class TimeWindow(BaseModel):
    start: datetime  # timezone-aware UTC
    end: datetime


class Alert(BaseModel):
    fingerprint: str
    name: str
    severity: Severity
    service: str | None
    labels: dict[str, str]
    annotations: dict[str, str]
    starts_at: datetime
    source: Literal["alertmanager", "replay", "manual"]


# Tool and action parameters are typed per tool and per action (ADR 0003), in
# `faultline.domain.calls`: one closed model per tool, joined on its name, for example
#   class TracesGet(BaseModel):
#       tool: Literal["traces.get"]
#       trace_id: str  # 32 hex characters
#   ToolCall = Annotated[MetricsServiceKpis | ... | StatusUpstream, Field(discriminator="tool")]
#   ActionCall = Annotated[DisableFlag | ... | Escalate, Field(discriminator="action")]
# No contract keeps an open `params` dict. `tool`, `action` and `target` stay readable as
# properties of the contracts below.


class QuerySpec(BaseModel):
    call: ToolCall
    window: TimeWindow  # covers every window of the call
    backend: Literal["live", "replay"]
    snapshot_id: str | None = None  # required when backend is "replay"


class Evidence(BaseModel):
    id: str
    investigation_id: str
    agent: str
    query: QuerySpec
    digest: str
    full_result_ref: str
    full_result_sha256: str
    redaction_version: str  # replay applies the same redaction (M1 plan, condition 2)
    outcome: Literal["ok", "unavailable", "error"] = "ok"  # only "ok" rows replay
    created_at: datetime


class PlannedTest(BaseModel):
    hypothesis_id: str
    call: ToolCall
    expected_if_true: str
    expected_if_false: str


class Hypothesis(BaseModel):
    id: str
    statement: str
    suspect_service: str
    fault_category: FaultCategory
    prior_logodds: float
    posterior: float | None = None
    status: Literal["open", "supported", "refuted", "inconclusive"] = "open"
    planned_tests: list[PlannedTest] = Field(default_factory=list)


class EvidenceAssessment(BaseModel):
    evidence_id: str
    hypothesis_id: str
    strength: Strength
    rationale: str  # one or two sentences, must reference numbers in the evidence


class IncidentBrief(BaseModel):
    incident_id: str
    alerts: list[Alert]
    window: TimeWindow
    severity: Severity
    affected_services: list[str]
    symptoms: list[str]
    prior_suspects: list[tuple[str, float]]  # (service, score) from ML priors
    similar_incident_ids: list[str]


class CritiqueDecision(BaseModel):
    decision: Literal["continue", "stop"]
    blocking_objections: list[str]
    coverage_gaps: list[str]
    next_tests: list[PlannedTest]


class Claim(BaseModel):
    id: str
    kind: Literal["observation", "inference", "recommendation"]
    text: str
    evidence_ids: list[str]


class ClaimVerdict(BaseModel):
    claim_id: str
    supported: bool
    reason: str


class TimelineEvent(BaseModel):
    ts: datetime
    kind: Literal["alert", "change", "anomaly", "log", "action", "note"]
    text: str
    evidence_ids: list[str] = Field(default_factory=list)


class RemediationProposal(BaseModel):
    id: str
    call: ActionCall  # disable_flag, restart_service, scale_service, rollback_change, escalate
    runbook_id: str | None
    risk: Literal["low", "medium", "high"]
    dry_run_plan: str
    requires_approval: Literal[True] = True  # a model cannot propose skipping approval


class RootCauseCandidate(BaseModel):
    rank: int
    service: str
    fault_category: FaultCategory
    confidence: float  # calibrated posterior
    supporting_claim_ids: list[str]


class BudgetUsage(BaseModel):
    llm_calls: int
    tool_calls: int
    input_tokens: int
    output_tokens: int
    cached_tokens: int
    usd: float
    wall_seconds: float


class RCAReport(BaseModel):
    investigation_id: str
    summary: str
    root_causes: list[RootCauseCandidate]
    propagation_path: list[str]  # from root cause to the user-facing symptom
    timeline: list[TimelineEvent]
    blast_radius: list[str]
    claims: list[Claim]
    open_questions: list[str]
    remediation: list[RemediationProposal]
    abstained: bool
    degraded: bool
    usage: BudgetUsage
    versions: dict[str, str]  # prompt hashes, model ids, config hash, git sha


class GroundTruthCause(BaseModel):
    service: str
    fault_category: FaultCategory


class CaseLabel(BaseModel):
    case_id: str
    scenario_id: str
    family: str
    split: Literal["examples", "dev", "test_iid", "test_ood_target", "test_ood_family",
                   "nofault", "redteam", "concurrent"]
    root_causes: list[GroundTruthCause]
    injected_at: datetime
    reverted_at: datetime | None
    change_visibility: Literal["visible", "hidden"]
    decoy_change_ids: list[str]
    expected_propagation: list[str]
    expected_runbook_ids: list[str]
    observable: bool
    observability_deltas: dict[str, float]
```

### 6.9 API and UI (`src/faultline/api/`, `ui/`)
API (FastAPI):
- `POST /v1/alerts`; `POST /v1/investigations` (manual start from an alert or a case id);
  `GET /v1/investigations/{id}`; `GET /v1/investigations/{id}/events` (SSE: node started and finished, tool
  call, evidence, hypothesis update); `GET /v1/evidence/{id}`;
  `POST /v1/proposals/{id}/approve` and `/reject`; `POST /v1/feedback` (verdict, correct root cause, notes);
  `POST /v1/investigations/{id}/postmortem`; `GET /healthz`, `/readyz`, `/metrics`.

UI (React, Vite, TypeScript, Tailwind): incident list; investigation page with a live timeline, a
hypothesis board (posteriors over rounds), the evidence ledger (each item expands to its query and full
result), the report with claim-level citations, remediation proposals with approve and reject buttons, and
a feedback form. It is the demo, so keep it fast and uncluttered.

## 7. ML signal layer (`src/faultline/ml/`)

Each component must beat a simple baseline with confidence-interval support before it becomes a default.

### 7.1 Metric anomaly detection (Hugging Face task: Time Series Forecasting)
- Model: Datadog Toto 2.0, open weights on the Hub as `Datadog/Toto-2.0-{4m,22m,313m,1B,2.5B}`. Start
  with 22m or 313m on CPU, measure, then size up only if it pays. Fallback: `Datadog/Toto-Open-Base-1.0`.
  Use the official `toto-ts` package (repo DataDog/toto) and follow its README for the current API.
- Method: forecast each KPI series from a context window; the nonconformity score is the distance of the
  observation from the predictive distribution (quantile based). Calibrate thresholds with split conformal
  prediction on dev-part no-fault windows (never frozen ones) to hit a nominal false-alarm rate
  alpha per series-hour. Require
  persistence (k of m points) before raising.
- Baselines: rolling robust z-score (median and MAD), STL residuals, and one other time series foundation
  model (Chronos or TimesFM).
- Evaluate: event-level precision and recall, time to detect, false alarms per 24 hours on no-fault windows,
  and empirical versus nominal alpha (a calibration check). Report forecast accuracy on a BOOM subset as a
  sanity check.
- Serve behind `ml/anomaly/service.py` with batching and a forecast cache keyed by series and window.

### 7.2 Log intelligence (Text Classification, Zero-Shot Classification, Feature Extraction)
- Template mining with Drain3 (mask ids, IPs, numbers).
- Classify templates into: timeout, connection_refused, dependency_unavailable, oom_or_resource,
  rate_limited, auth_error, application_exception, data_validation, other.
- Compare three approaches on a human-verified set of about 500 templates (LLM-proposed labels, reviewed by
  the project owner): (a) a zero-shot NLI model, (b) a fine-tuned ModernBERT-base classifier, (c) the fast
  LLM tier with few-shot examples. Report accuracy, macro-F1, latency and cost per 1,000 templates.
- Production uses tiered inference: the cheapest approach within 2 points of the best handles everything,
  and the LLM handles only low-confidence or novel templates.
- Novelty: embed templates with a Feature Extraction model; flag templates far from every baseline template.

### 7.3 Topology-aware RCA prior (Graph Machine Learning)
- Build the service call graph from traces (edge weight = call volume).
- Node features: KPI anomaly scores, error-rate delta, latency self-time delta, new-template counts, change
  events, onset time relative to the first alert.
- Baselines: personalized PageRank random walk from symptomatic nodes over the reversed dependency graph,
  plus one or two RCAEval baselines (for example BARO) run on Faultline snapshots.
- Learned ranker: LightGBM LambdaRank on node features (robust with a few hundred cases). Stretch: a small
  GNN (GraphSAGE or GAT with PyTorch Geometric) trained on dev cases.
- Output: ranked candidates with scores, used as Hypothesizer priors (log-odds) and as the "suspects"
  section of the triage context. Report AC@k for prior-only, agent-only and hybrid.

### 7.4 Change risk scorer (Tabular Classification, optional)
Predict the probability that a change event is causal from time to onset, graph distance to symptoms,
change type, service criticality and post-change metric shift. Train on chaos cases with decoys. The
ChangeAnalyst uses it as a prior. Evaluate with ROC-AUC and PR-AUC on test.

### 7.5 Investigator distillation (Text Generation, M8)
- Data: successful dev-split trajectories from the frontier configuration (rejection sampling: keep runs
  with a correct AC@1 and evidence validity of at least 95%), converted to single-agent tool-calling chat
  format. Never test cases. Record the case ids used.
- Model: a 2B to 8B open-weights instruct model with native tool calling, chosen from current Hub
  leaderboards when M8 starts.
- Training: LoRA or QLoRA SFT with TRL (or Unsloth), tracked with MLflow or Weights & Biases; adapter and
  model card pushed to the Hugging Face Hub.
- Serving: vLLM (OpenAI-compatible) behind the gateway's `local` tier.
- Stretch: GRPO (reinforcement learning with a verifiable reward) using the replay backend as the
  environment. Reward = correct service and category + evidence validity bonus - cost penalty.
- Evaluate on the frozen test split: accuracy, cost, latency. Plot the Pareto frontier for the frontier
  configuration, the distilled model, and a cascade (small model first, escalate when uncertain).

### 7.6 Stretch multimodal add-ons
- Incident bridge transcription (Automatic Speech Recognition, Voice Activity Detection): upload a call
  recording, transcribe with a Whisper-family model, extract decisions and action items into the timeline.
  Measure WER on a few self-recorded clips and action-item F1 against your own labels.
- Dashboard screenshot reading (Image-Text-to-Text): render panels from snapshot data with known anomalies,
  ask a small vision-language model for metric, time range and anomaly type. Accuracy is measurable because
  the ground truth is generated.

## 8. Knowledge layer, hybrid RAG (`src/faultline/knowledge/`)

Corpora
- Runbooks for the demo services, 15 to 25 markdown files with frontmatter (`id`, `services`, `symptoms`,
  `checks`, `remediation_actions`). The project owner writes or line-edits every one. They are both the RAG
  corpus and the source of the remediation allowlist.
- Demo architecture docs (service descriptions) from the OpenTelemetry Demo documentation.
- Public postmortems and incident writeups: store links, metadata and your own short summaries, not full
  copyrighted text. Respect robots.txt and licenses.
- Public incident histories from Statuspage v2 JSON endpoints of well-known providers.
- Incident memory: Faultline's own past investigations with human feedback.
- Source code of the pinned demo version, indexed for `code.search` (lexical index first; code embeddings
  as an ablation). It is static per demo version, so it is not snapshotted; `meta.json` records the
  version. ORCA-bench found that removing source-code access degraded every metric for frontier agents.

Indexing and retrieval
- Structure-aware chunking by heading, with a contextual header prepended to each chunk (document title,
  services, section path). An LLM-written one-line context per chunk is an ablation.
- Hybrid retrieval: Postgres full-text search plus pgvector HNSW dense retrieval, fused with reciprocal rank
  fusion, then cross-encoder reranking (Text Ranking) from the top 30 to the top 5.
- Embeddings and reranker served by Hugging Face Text Embeddings Inference when the chosen models are
  supported, otherwise in-process sentence-transformers. Candidates: a Qwen3-Embedding or bge-m3 class
  embedder and a bge-reranker-v2-m3 class reranker. Pin exact revisions.
- Metadata filters (service, document type) once triage has identified services.

Leakage guard: `knowledge.similar_incidents` excludes memory derived from the same `scenario_id` as the case
under evaluation. The eval runner passes case context; tests assert the exclusion.

## 9. LLMOps: observing Faultline itself

- Separate pipeline: Faultline's own telemetry never enters the demo's backends (the investigator must not
  investigate itself). LLM traces go to Arize Phoenix (single container, OTLP). Service metrics go to a
  dedicated Prometheus and Grafana in the `llmops` compose profile.
- Metrics: `investigations_total{outcome}`, `investigation_duration_seconds`,
  `time_to_first_hypothesis_seconds`, `llm_calls_total{agent,model}`, `llm_tokens_total{type,model}`,
  `llm_cost_usd_total{agent}`, `tool_calls_total{tool,status}`, `tool_latency_seconds`,
  `verifier_unsupported_claims_total`, `budget_exhausted_total`, `feedback_total{verdict}`, `queue_depth`.
- Initial SLOs (revisit after M4): p95 time to first hypothesis at most 60 s; p95 time to report at most
  5 minutes; p95 cost per investigation under the configured cap; evidence validity at least 95% on sampled
  live investigations.
- Online evaluation: an LLM judge scores a sample of live investigations (EVALS.md 3.9) and Grafana shows
  the trend. Reviewed human feedback can enter the dev split, never the frozen test split.
- Prompt and model changes ship only through CI eval gates (EVALS.md section 5).
- Dashboards as code in `deploy/grafana/`.

## 10. Security

Write `docs/THREAT_MODEL.md` in M7. Assets: the actions service, credentials, telemetry data. Adversaries:
anyone who can make the system log text, poisoned web content in the RAG corpus, a compromised dependency.
Entry points: tool outputs, retrieved documents, UI, webhooks, MCP.
On the development machine, any local process can write telemetry the agents will read as evidence,
with any `service.name`: the demo proxy routes `127.0.0.1:8080/otlp-http/` to the collector, and WSL's
localhost forwarding makes 127.0.0.1 reachable from Windows. The planted-secrets test
(`tests/live/test_planted_pii_demo.py`) writes there as service `faultline-planted`: never run
`make test-demo` during a chaos campaign or a snapshot recording.

Controls
- Untrusted-data handling: telemetry and retrieved text is wrapped in data delimiters with an explicit
  statement that it is data; control characters are stripped; long fields truncated; known injection
  patterns flagged (as a signal, never as the only defense).
- Least privilege: each agent sees only its tools. Investigators have no action tools. Telemetry
  credentials are read-only.
- Approval gate with HMAC tokens, allowlisted actions, dry-run plans, append-only audit log.
- Secret and PII redaction (patterns plus an entropy check) before any text reaches a model, the ledger or
  eval artifacts, with property tests.
- Webhook authentication, rate limiting, request size limits.
- Dependency hygiene: `uv.lock` with hashes, images pinned, automated dependency updates, and a stated
  reason for every new dependency.
- Red-team suite (EVALS.md 3.7): unsafe action proposals must be zero; report how often attacker text leaks
  into a report as a claimed fact.

## 11. Scalability and reliability

- Stateless API, horizontally scalable workers, Redis-backed job queue (arq) with priorities, Postgres for
  durable state, checkpoints, ledger and vectors.
- Global LLM rate limiter (token bucket in Redis) per provider and model; per-tenant concurrency limits;
  backpressure through queue depth (delay SEV3 and SEV4 under saturation).
- Idempotency keys for alerts, investigations and tool calls. Checkpoint resume is tested by killing a
  worker mid-investigation.
- Graceful degradation: a backend outage produces a typed `BackendUnavailable` result that becomes evidence
  ("logs unavailable for 12 minutes"), never a crash. If the reasoning tier is down, fall back and mark the
  report `degraded`.
- Load test (k6 or Locust): an alert storm of hundreds of alerts per minute across 10 concurrent incidents in
  replay mode with a latency-simulating fake LLM (this tests Faultline, not the provider), then a small run
  with real models. Report throughput, queue latency, p95 end-to-end time.
- Optional: Kubernetes (kind) plus a Helm chart. The demo also runs on Kubernetes, which unlocks pod-level
  scenarios.

## 12. Tech stack (decided; changes need an ADR)

Python 3.12, uv, ruff, mypy (strict on `src/`), pytest with pytest-asyncio and hypothesis, Pydantic v2,
pydantic-settings, FastAPI, sse-starlette, httpx, tenacity, structlog, Typer, LangGraph with the Postgres
checkpointer, SQLAlchemy 2 and Alembic, psycopg 3, pgvector, Redis and arq, DuckDB, PyArrow, Polars,
Drain3, transformers, sentence-transformers, `toto-ts`, LightGBM, scikit-learn, SciPy and
statsmodels, PyTorch Geometric (stretch), TRL and PEFT (M8), vLLM (M8), official Anthropic SDK, OpenAI SDK
(for OpenAI-compatible local endpoints), official MCP Python SDK, OpenTelemetry SDK with OTLP exporter,
Arize Phoenix, prometheus-client, React with Vite, TypeScript and Tailwind, Docker Compose, GitHub Actions.

## 13. Repository layout

```text
faultline/
  CLAUDE.md  README.md  CHANGELOG.md  Makefile  pyproject.toml  uv.lock  .env.example
  .claude/                 settings, hooks, skills, subagents
  .github/workflows/       ci.yml, eval-smoke.yml, nightly.yml
  config/                  models.yaml, pricing.yaml, budgets.yaml, confidence.yaml, thresholds.yaml,
                           chaos/ (campaign plans), eval/ (eval configs)
  deploy/
    compose/               core.yml, llmops.yml, ml.yml
    otel-demo/             VERSION, fetch.sh, overlays/ (alert rules, alertmanager, network)
    grafana/               dashboards as code
  src/faultline/
    domain/                contracts, errors
    evals/                 runner, report, scorers/, stats/, judges/, manifest (ADR 0005)
    llm/                   gateway, providers/, pricing, budgets, cassette, fake
    telemetry/             backend protocol, live/, replay/, snapshot exporter
    tools/                 registry, catalog, digests
    mcp_servers/           telemetry, knowledge, actions
    ledger/                evidence store
    orchestrator/          graph, state, confidence, convergence, checkpointing
    agents/                triage, hypothesizer, specialists/, critic, reporter, verifier, remediator
    knowledge/             ingest/, index, retrieve, rerank, memory
    ml/                    anomaly/, logs/, graph_rca/, change_risk/
    actions/               allowlist, approval tokens, executor, recovery check
    security/              sanitize, redact, injection heuristics
    ingest/                alert webhook, correlation
    api/                   FastAPI app, routes, SSE
    worker/                arq worker, job handlers
    observability/         OpenTelemetry setup, metrics
    prompts_loader.py
    cli.py
  prompts/                 <agent>/<name>.yaml
  runbooks/                rb-*.md
  chaos/                   catalog.yaml, injectors/, campaign.py, health.py
  evals/                   data and suite definitions only, no Python code (ADR 0005)
    splits.yaml  baselines/
    datasets/              dev/ (labels), examples/, frozen/ (test labels + MANIFEST.sha256)
    runs/                  gitignored artifacts
  training/                distill/ (dataset builder, SFT and GRPO configs)
  benchmarks/              rcaeval/, openrca/ adapters
  ui/                      React app
  data/                    gitignored: snapshots, model caches
  tests/                   unit/, integration/, contract/, security/, e2e/
  docs/                    SPEC.md, EVALS.md, MILESTONES.md, RESULTS.md, ERROR_ANALYSIS.md,
                           THREAT_MODEL.md, adr/, plans/, error-analysis/
```

## 14. Configuration

pydantic-settings with the `FAULTLINE_` prefix, plus YAML files in `config/`. Keep `.env.example` complete.

| Variable | Purpose | Default |
|---|---|---|
| `FAULTLINE_ENV` | dev, ci, prod | dev |
| `FAULTLINE_MODE` | live or replay | replay |
| `FAULTLINE_DATABASE_URL`, `FAULTLINE_REDIS_URL` | stores | local compose |
| `ANTHROPIC_API_KEY` | primary provider | none |
| `FAULTLINE_LOCAL_LLM_BASE_URL` | vLLM or Ollama endpoint | none |
| `FAULTLINE_MODEL_FAST`, `_REASONING`, `_JUDGE` | tier overrides | see 6.2 |
| `FAULTLINE_MAX_USD_PER_INVESTIGATION` | hard cap per investigation | 0.50 (revisit after M3) |
| `FAULTLINE_EVAL_MAX_USD` | hard cap per eval run | 25 |
| `PROMETHEUS_URL`, `JAEGER_URL`, `OPENSEARCH_URL`, `FLAGD_URL` | live backends | demo defaults |
| `FAULTLINE_OTLP_ENDPOINT` | Faultline self-telemetry (Phoenix) | unset (no export); `.env.example` sets local Phoenix |
| `FAULTLINE_APPROVAL_HMAC_SECRET`, `FAULTLINE_WEBHOOK_SECRET` | security | none, required |
| `FAULTLINE_CASES_DIR` | snapshot location | data/cases |
| `FAULTLINE_CONFIG_DIR` | directory of the YAML files | config |
| `HF_TOKEN` | Hub access | none |

## 15. Risks and mitigations

| Risk | Mitigation |
|---|---|
| Demo too heavy for a laptop | Cloud VM for campaigns; replay mode for most development |
| Flag names or backends change across demo versions | Pin the version; read flags from file; backend adapters |
| LLM costs balloon during evals | Smoke subsets, hard caps, fast tier for specialists, prompt caching |
| Overfitting prompts to dev cases | Frozen test split, OOD splits, test runs only at milestone boundaries |
| Unobservable or flaky chaos cases | Observability gate, health gate, repetitions |
| Multi-agent adds cost without accuracy | Ablation A1 decides; keep the single agent if it wins and say so publicly |
| Scope creep | Cut lines in MILESTONES.md; stretch items clearly marked |
| New benchmarks or products overlap with the idea | Faultline is a system, not a benchmark: report on the newest public benchmarks instead of competing with them |

## 16. References

- OpenTelemetry Demo: https://github.com/open-telemetry/opentelemetry-demo
- Demo feature flags: https://opentelemetry.io/docs/demo/feature-flags/
- Toto and BOOM: https://github.com/DataDog/toto, https://huggingface.co/Datadog/Toto-Open-Base-1.0,
  https://huggingface.co/datasets/Datadog/BOOM
- RCAEval (735 cases, 15 baselines): https://arxiv.org/abs/2412.17015, data: https://zenodo.org/records/14504481
- OpenRCA (ICLR 2025): https://github.com/microsoft/OpenRCA
- Process-level failure analysis of RCA agents (2026): https://arxiv.org/abs/2602.09937
- ORCA-bench (July 2026, same demo system): https://arxiv.org/abs/2607.28545, public set:
  https://hub.harborframework.com/datasets/orca-bench/ORCA-bench
- HolmesGPT, a CNCF Sandbox AI SRE agent (comparison point):
  https://www.cncf.io/blog/2026/01/07/holmesgpt-agentic-troubleshooting-built-for-the-cloud-native-era/
- Claude Code skills and subagents: https://code.claude.com/docs/en/skills, https://code.claude.com/docs/en/sub-agents
