# 0010. An investigation's windows come from its alert, never from the case

- Date: 2026-10-17
- Status: Proposed (the rule is the owner's decision of 2026-10-17; the offsets and the alert rule
  are this ADR's proposal)

## Context
Everything an agent sees during an evaluation must also exist in production (owner, 2026-10-17).
The M1 tools broke that. The topology tools read the service graph of the case's control window
(T0 - 32 min to T0 - 12 min), and `faultline tools call` and the parity tests took their range and
clock from `case.yaml`. A control window is chosen with knowledge of T0, which no production agent
has, and a digest that prints it tells the agent roughly when the fault started. Live mode had no
source of its own for this window: its only callers were the recorder and the parity test, both
reading the case. The demo also had no incident alert rule, only the always-firing watchdog, so a
case had no alert to derive anything from.

## Decision
1. Agent-side code (tools, live and replay backends, MCP servers, agents, orchestrator) never reads
   `case.yaml`. A contract test scans those modules and runs every tool, and `faultline tools call`,
   on a snapshot without the file (`tests/contract/test_case_isolation.py`).
2. An investigation's windows come from its alert, by one rule in `telemetry/reference.py`, the same
   live and on replay. With A the alert's start truncated to the second, the reference window is
   A - 32 min to A - 12 min, and the investigation's range is A - 2 h up to now. On replay, now is
   the end of the recorded data. The watchdog never starts an investigation.
3. Snapshot format 2. `meta.json` records the extents of the data (metrics, events, topology), and
   replay reads them instead of the case's windows. `case.yaml` names the case's alert: the first
   one, the watchdog aside, that started from T0 to the end of the incident. The recorder reads the
   service graph over that alert's reference window, and refuses a case without such an alert or
   whose reference window reaches the injection or a decoy.
4. One incident alert rule in the demo overlay until M2 designs the catalog: the metric catalog's
   `error_ratio` above 5 % for 1 minute (a fault-free hour measured at most 1.45 %), which keeps
   firing for 10 minutes after it clears so the recording still finds it.

## Alternatives considered
- Keep the control window as the investigation's baseline: it is computed from T0, so every
  evaluation would hand the agent a hint that production never gives. Rejected by the owner.
- Hide the window from the digests but keep reading it from the case: the agent would still work
  from a baseline chosen with knowledge of T0, and a digest could no longer say what it read.
- Anchor on the time the investigation starts instead of the alert: on replay that time is
  arbitrary, and in production an investigation starts from an alert.
- Compute the service graph on replay for any window from the stored traces: replay keeps 10 % of
  OK traces, so its call counts would differ from Jaeger's (ADR 0006, point 2).

## Consequences
- Good: an evaluation shows the agent only what production would show, and one function builds the
  context for the CLI, the parity tests and the MCP server (M1 slice 8).
- Good: replay needs only `meta.json` and the data files.
- Bad: a snapshot holds the service graph of one alert's reference window. An investigation that
  starts from another alert of the same snapshot gets a refusal from the topology tools.
- Bad: an alert that fires more than 12 minutes after the fault has the fault in its reference
  window. The recorder refuses such a case; it cannot happen in M1, whose case alert starts within
  the 10 minute incident window.
- Bad: one alert rule pulled forward from M2, its threshold set from one fault-free hour.
- Open for slice 8: live use without an alert (an ad hoc question) needs an anchor too.

## Revisit if
- M2 campaigns refuse more than 10 % of cases for a late or missing alert.
- M3 starts investigations from alert groups: the anchor becomes the group's first alert, and a
  snapshot may need the graph of each alert's reference window.
