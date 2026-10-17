# 0006. Parity between live and replay: derived series, deterministic trace selection, complete reads

- Date: 2026-10-11
- Status: Proposed
- Number reserved by the M1 plan (contradictions 1 and 2, accepted with the plan on 2026-09-27);
  points 3 to 6 below come from slice 7 and wait for the owner.

## Context
SPEC 4.2 requires a replayed snapshot to give the same digests as live mode. Six things broke that:
1. Replay cannot recompute PromQL (`rate`, `histogram_quantile`) from raw samples and get Prometheus's
   numbers.
2. A snapshot keeps 10 % of OK traces (SPEC 5.5); live Jaeger holds all of them.
3. A Jaeger search returns at most `searchDepth` (100) traces per service, chosen by Jaeger. The
   demo produces about 670 traces a minute (measured 2026-10-11), so a 10 minute search saw a few
   percent of its window, and which few was not reproducible.
4. Live `topology` read the last hour before the wall clock, while replay held the control window.
5. Snapshot text is redacted when written; tools redact again when they read.
6. Jaeger's memory store keeps 25,000 traces (`MEMORY_MAX_TRACES`), about 37 minutes at that load,
   and forgets the oldest first; a default snapshot covers 42 minutes of traces.

## Decision
1. A fixed catalog of named PromQL templates (`metric_catalog.py`), evaluated by Prometheus at 15 s on
   a grid aligned to the epoch. Snapshots store their outputs; the catalog hash is in `meta.json`.
2. One deterministic trace selection in both modes: every error trace, OK traces where
   `int(trace_id[-8:], 16) % 100 < 10`. Live `find_spans` and `get_trace` apply it. Snapshots store
   whole kept traces (a span may start outside the event window if its trace has one inside).
3. Live trace search is complete: an answer with 100 traces is discarded and its window halved, until
   every answer holds fewer. Bounds: 2,000 requests and 100,000 spans per call, no split below 1 ms;
   past them the call fails as `unavailable`, never silently partial.
4. `TelemetryBackend.topology(window)` takes the window; replay refuses any other window than the one
   it recorded. Tools pass the reference window derived from the alert (revised on 2026-10-17 by
   ADR 0010; the first version passed the case's control window, which agents may not know).
5. The exporter stores text as `sanitize` without its length cap. Cleaning stored text equals cleaning
   raw text (tested on 5,000+ corpus and demo texts, 500+ attribute maps, and Hypothesis inputs).
6. The exporter refuses a snapshot whose first trace minute holds less than half the control window's
   median, since the memory store has then forgotten the start.

## Alternatives considered
- Store raw series and recompute in DuckDB: numbers differ from Prometheus at the edges of every
  `rate` window; rejected.
- Keep `searchDepth` searches and compare only on small windows: parity would hold for the test and
  not for investigations, and counts over traces stay arbitrary; rejected.
- Raise `searchDepth` to the store size: Jaeger answers 500 above `max_traces`, and one minute of
  window already returned 18 MB over all services (measured 2026-10-11), against a 16 MB cap per
  answer; rejected.
- Record raw text and redact only at read time: a snapshot on disk (and the M9 dataset) would hold
  secrets; rejected.

## Consequences
- Good: the same call gives the same digest in both modes (CI: `test_parity_recorded.py`, two fake
  demos, every v1 tool); live trace counts no longer depend on Jaeger's choice.
- Bad: live trace tools over a 10 minute window need about 40 s at the demo's load (4 s per minute
  of window measured on 2026-10-11, extrapolated), beyond the 10 s tool timeout. An unfiltered
  window can exceed 100,000 spans and fail.
- Bad: `traces.get` answers "unknown" live for an OK trace outside the 10 % sample.
- The retention guard makes the default windows impossible with upstream's 25,000 traces in
  memory. Chosen (owner, 2026-10-11): more Jaeger memory. The demo overlay keeps 60,000 traces
  (about 90 minutes at the 2026-10-11 load) and raises Jaeger's memory limit from 1200M to 1600M
  (`test_jaeger_holds_a_whole_snapshot_window`); the guard stays. The peak memory of the VM and of
  Jaeger is measured on the M1 acceptance run and written in `docs/ENVIRONMENT.md`. Shorter
  windows were not chosen. Recording during the incident is left to M2's campaign runner, which
  also evaluates Jaeger's on-disk store, since the memory store loses every trace on a restart.
- Bad: on an 11 GB VM, Jaeger may now use 400 MiB more than upstream's limit. It used 483 MiB at
  25,000 traces (2026-10-11); 60,000 were estimated at about 0.6 GB more, not yet measured.

## Revisit if
- A live trace tool times out on more than 10 % of calls in an M3 eval run: move traces to a
  persistent store (Jaeger with Badger or OpenSearch) that can count and filter server side.
- A parity run on the demo shows any differing digest that this ADR does not explain.
