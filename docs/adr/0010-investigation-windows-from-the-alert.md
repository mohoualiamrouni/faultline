# 0010. An investigation's windows come from its alert, never from the case

- Date: 2026-10-17
- Status: Accepted (2026-10-18, owner: the rule of 2026-10-17 with these offsets, and the known
  limit below)

## Context
Everything an agent sees during an evaluation must also exist in production (owner, 2026-10-17).
The M1 tools broke that. The topology tools read the service graph of the case's control window
(T0 - 32 min to T0 - 12 min), and `faultline tools call` and the parity tests took their range and
clock from `case.yaml`. A control window is chosen with knowledge of T0, which no production agent
has, and a digest that prints it tells the agent roughly when the fault started. Live mode had no
source of its own for this window: its only callers were the recorder and the parity test, both
reading the case. The demo also had no incident alert rule, only the always-firing watchdog, so a
case had no alert to derive anything from.

A first version of this ADR cut the snapshot's data by the case's windows and set the replay clock
at T0 + 10 min. The security and evaluation reviews of 2026-10-17 showed that this still handed the
agent T0: the data's extents and the clock follow from it, and replay refusals printed the
extents.

## Decision
1. Agent-side code (tools, live and replay backends, MCP servers, agents, orchestrator) never reads
   `case.yaml`. `tests/contract/test_case_isolation.py` checks it four ways: a scan, deny by
   default, of every module of `src` outside a short evaluation-side list; Python's audit hook,
   which sees no open of `case.yaml` while every tool answers; a perturbation test, in which two
   snapshots with the same data and alert but another T0, other case windows, decoys, scenario and
   label give byte-identical answers, refusals and clock; and every tool, and
   `faultline tools call`, on a snapshot without the file.
2. An investigation's windows come from its alert, by one rule in `telemetry/reference.py`, the same
   live and on replay. A is the alert's start floored to the 15 s grid of the metric catalog. The
   reference window, which the topology tools read, is A - 32 min to A - 12 min. The investigation's
   range is A - 2 h up to now, and trace and log windows are cut to the events' range, A - 47 min
   up to now. On replay, now is A + 5 min. The watchdog never starts an investigation.
3. Snapshot format 2. The data is cut by A, never by the case: catalog series from A - 2 h 15 min,
   traces, logs and alerts from A - 47 min, all ending at A + 5 min, while the fault is still on;
   the service graph covers the reference window. `meta.json` records these extents, the commit
   that recorded the snapshot and the sha256 of the alert rules. The agent side reads only its
   data part (`DataMeta`: extents, catalog, redaction version, sampling), not the recording time,
   which follows T0 by minutes, nor the manifest's hash of `case.yaml`, which a dictionary of
   plausible cases would reverse. Replay refusals name no time, a replay starts only from the
   alert its data follows, and `traces.get` keeps the spans that start in the events' range.
   `case.yaml` names the case's alert by fingerprint and start: the first alert of one of
   Faultline's incident rules that started from T0 to the end of the incident. The recorder
   refuses a case, which then counts as not recorded, when it has no such alert, when the alert
   started more than 12 minutes after T0 (its reference window would reach the injection), or
   when it did not start more than 5 minutes before the incident's end (the data would show the
   recovery). The 15 minutes of margin let the case's 2 h of history before T0 and its control
   window from T0 - 32 min fit for every alert it keeps.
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
- Cut the data by the case's windows (this ADR's first version): the extents and the replay clock
  then follow from T0.
- End the data at the end of the incident: the agent would see the recovery and the change that
  undid the fault, which an investigation in production does not see while the fault is on.

## Consequences
- Good: an evaluation shows the agent only what production would show, and one function builds the
  context for the CLI, the parity tests and the MCP server (M1 slice 8).
- Good: replay needs only `meta.json` and the data files.
- Bad: a snapshot holds the service graph of one alert's reference window. An investigation that
  starts from another alert of the same snapshot gets a refusal from the topology tools.
- Bad: an alert that fires more than 12 minutes after the fault has the fault in its reference
  window, so the recorder refuses the case. Which cases are refused depends on how fast a fault
  shows, so refusals are logged and counted per family (M1 plan, notes for M2). M1's rule fires
  after 1 minute above its threshold (`for: 1m`); the acceptance run keeps the fault on for
  17 min 15 s, so that any alert it keeps finds the fault still on 5 minutes later, and records
  how long after T0 the alert fired.
- Bad: the replay stops 5 minutes after the alert, so an evaluation cannot ask how the incident
  developed after that, and evaluation code must cut the case's incident window at the data's
  end. Each snapshot holds 15 more minutes of series than the agent can reach, the margin that
  lets the case's windows fit.
- Known limit, accepted with the ADR (owner, 2026-10-18): the 12-minute limit excludes faults
  that start slowly, such as a memory leak whose alert fires 30 minutes after T0. In M2 that
  would be a hidden selection filter, and it would make the benchmark easier. The recorder
  therefore journals every case it refuses (`refused.jsonl` in the cases directory, with the
  reason and the alert's delay), never in silence, and M2 acts before it collects: either windows
  per fault family (the reference window's offsets set from the family's measured alert delays),
  or a reference window the agent chooses among the series it has (any stretch of the 2 hours
  before the alert), the two measured against each other on the dev split.
- Bad: one alert rule pulled forward from M2, its threshold set from one fault-free hour.
- Open for slice 8: live use without an alert (an ad hoc question) needs an anchor too.

## Revisit if
- M2 campaigns refuse more than 10 % of a family's cases for a late or missing alert.
- M3 starts investigations from alert groups: the anchor becomes the group's first alert, and a
  snapshot may need the graph of each alert's reference window.
