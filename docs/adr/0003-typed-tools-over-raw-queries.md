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

### Typed parameters per tool (decided by the owner, 2026-09-25; implemented in M1)
Tool and action parameters are typed per tool: one pydantic model per tool (and per remediation
action), joined in a discriminated union on the tool name, for example
`ToolCall = Annotated[MetricsCompare | TracesSlowest | ..., Field(discriminator="tool")]`, where
each member carries `tool: Literal["metrics.compare"]` and its own typed fields. No contract keeps
an open `params: dict[str, JsonValue]`.

Reasons:
- Constrained decoding. Anthropic structured outputs cannot express an untyped value, and the SDK
  closes every object (`additionalProperties: false`). With an open dict, the seven contracts below
  are sent unconstrained today (M0 plan, risk 14). A discriminated union compiles to `anyOf` of
  closed objects, which structured outputs accept.
- One definition of each tool's input. The same model validates what the model proposes, what the
  tool executes and what `QuerySpec` replays, so a parameter cannot be accepted by one and rejected
  by another.
- The rest of this ADR assumes it: templates with typed parameters are the defence against query
  injection, and an open dict would let an agent pass any key to a tool.

Contracts to migrate in M1 (SPEC 6.8 is updated in the same change):
- declaring `params` directly: `QuerySpec`, `PlannedTest`, `RemediationProposal`;
- containing one of them: `Evidence` (`QuerySpec`), `Hypothesis` (`PlannedTest`),
  `CritiqueDecision` (`PlannedTest`), `RCAReport` (`RemediationProposal`; claims cite evidence
  by id).

The same applies to any map the model must write. Under constrained decoding an open
`dict[str, str]` does not fail: it is closed to an empty object, so the model can only return `{}`.
Maps written by code, not by the model (`Alert.labels` and `annotations`, `RCAReport.versions`,
`CaseLabel.observability_deltas`), stay maps but are filled outside the model's output: the prompt's
output model either leaves them out or the orchestrator sets them after validation.

Acceptance in M1: `anthropic.transform_schema` succeeds on the output model of every prompt, a
schema scan finds no open map in those output models (both unit tests), and the gateway's
`constrained_decoding` is true for every prompt.

## Alternatives considered
- Raw query tools (`promql(query)`, `logs_query(dsl)`): maximum flexibility, but outputs are unbounded,
  replay would need a PromQL engine over snapshots, and malformed queries waste budget.
- Push pre-computed telemetry summaries into the first prompt: no tool calls, but the agent cannot test
  a hypothesis, and summary size grows with the number of services.

## Consequences
- Every claim in a report can cite evidence that replays to the same digest.
- Tool outputs are bounded, so budgets are predictable.
- Adding a tool means adding its parameter model to the union; the union's JSON schema grows with
  the catalog, which counts against the prompt budget of agents that plan tool calls.
- A question outside the catalog cannot be asked until a tool is added. The catalog becomes a product
  surface to maintain, and ablation A7 measures what it costs in accuracy.

## Revisit if
- Ablation A7 shows templated tools plus SQL beating templated tools only by more than the 95 percent
  confidence interval on the dev split.
- `missing_tool` (EVALS.md section 7) represents more than 10 percent of the labelled failures over
  two consecutive dev runs, with at least 40 labelled failures in total.
