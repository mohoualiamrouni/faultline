# 0003. Typed tools over raw query languages

- Date: 2026-09-24
- Status: Proposed

## Context
Agents need metrics, logs, traces, topology and change history from Prometheus, Jaeger and OpenSearch.
Letting the model write PromQL or search DSL directly invites syntax hallucinations, unbounded results
that flood the context, and query injection through telemetry text. Telemetry is attacker-reachable:
ordinary error-producing HTTP requests can plant payloads in logs that an AIOps agent then reads
(REFERENCES 30). OpenRCA argues for giving the agent code to query telemetry instead of pushing
telemetry into the context (REFERENCES 11).

## Decision
In the default configuration the model never writes raw PromQL, search DSL or SQL. Tools are
parameterized templates with typed parameters (SPEC 6.4): each returns a digest within a token budget
(default 800 tokens), writes an `Evidence` row with a replayable `QuerySpec`, and wraps untrusted text
as data after sanitizing and redacting it. Live and replay backends implement the same protocol, and
parity tests require identical digests. The sandboxed `analysis.sql` tool (SPEC 6.4.3) exists only as
ablation A7.

## Alternatives considered
- Raw query tools (`promql(query)`, `logs_query(dsl)`): maximum flexibility, but outputs are unbounded,
  replay would need a PromQL engine over snapshots, and malformed queries waste budget.
- Push pre-computed telemetry summaries into the first prompt: no tool calls, but the agent cannot test
  a hypothesis, and summary size grows with the number of services.

## Consequences
- Every claim in a report can cite evidence that replays to the same digest.
- Tool outputs are bounded, so budgets are predictable.
- A question outside the catalog cannot be asked until a tool is added. The catalog becomes a product
  surface to maintain, and ablation A7 measures what it costs in accuracy.

## Revisit if
- Ablation A7 shows templated tools plus SQL beating templated tools only by more than the 95 percent
  confidence interval on the dev split.
- `missing_tool` (EVALS.md section 7) represents more than 10 percent of the labelled failures over
  two consecutive dev runs, with at least 40 labelled failures in total.
