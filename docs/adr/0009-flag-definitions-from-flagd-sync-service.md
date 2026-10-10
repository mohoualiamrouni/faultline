# 0009. Read flag definitions from flagd's gRPC sync service

- Date: 2026-10-10
- Status: Accepted

Numbered 0009 because the M1 plan already reserves 0006 (derived series and trace selection),
0007 (change feed store) and 0008 (evidence store), and the code cites 0006.

## Context
The flag watcher writes every flag change into the change feed with a time interval (M1 plan,
condition 3). Its first version resolved all flags with `ResolveAll` and an empty evaluation
context, then compared variants. The owner's audit of 2026-10-10 found that this misses
`productCatalogFailure`, one of the demo's main faults. The demo's flag UI turns that flag on by
editing `targeting.if[1]` (`src/flagd-ui/lib/flagd_ui/storage.ex` l. 87-95), and its rule only
matches `product_id == OLJCESPC7Z`. With an empty context the answer is `off` (`TARGETING_MATCH`)
before and after, so the watcher records nothing.

flagd v0.16.0 (pinned) has one API that returns definitions: `flagd.sync.v1.FlagSyncService/
FetchAllFlags` on port 8015. It is on by default and speaks native gRPC only, with no Connect or
JSON handler and no reflection (`flagd/pkg/service/flag-sync/sync_service.go` l. 83-108). The
evaluation port 8013 returns values only. Port 8014 has health and metrics only. OFREP returns
evaluations only.

## Decision
- The watcher keeps `EventStream` on 8013 as its trigger. On each `configuration_change`, and on
  `provider_ready` after a reconnect, it calls `FetchAllFlags` and compares per flag `state`,
  `defaultVariant`, `variants` and `targeting` (canonical JSON). `source` and `metadata` are
  ignored.
- `ts_latest` is the time of the `FetchAllFlags` answer. An empty answer is retried 3 times, 2 s
  apart, and is never accepted as a state.
- The client uses `grpcio` (1.84.0, cp312 aarch64 wheel) with `types-grpcio` for mypy. The two
  messages are encoded and decoded by hand from the pinned schema, so there are no generated stubs
  and no vendored `.proto`.
- The demo overlay publishes `127.0.0.1:8015:8015`. The address is `FLAGD_SYNC_ADDRESS`.

## Alternatives considered
- Hash the mounted `demo.flagd.json` on the host. Rejected: it only works when Faultline runs on
  the demo's host, and it reads the file rather than what flagd serves (it skips flagd's merge
  of sources and `$evaluators` expansion).
- Record only the `EventStream` notification types (`write`, `update`, `delete`). flagd computes
  them from the definitions (`core/pkg/notifications/notifications.go` l. 59-65), so the
  targeting toggle is seen. Rejected: the change says that a flag changed, not how. "targeting
  `off` -> `on` branch" is the evidence an investigator needs.
- `SyncFlags` (server stream of full snapshots) instead of `EventStream` plus a fetch. Rejected
  for now: it has no keep-alive, so the stream cannot narrow a change's interval, which
  `EventStream`'s 20 s keep-alive does.

## Consequences
- Good: a change in targeting, variants, default variant or state is recorded with its before
  and after values. A restart produces no false removals.
- Bad: a second flagd port and a native dependency (`grpcio`, about 6 MB). The hand decoder must
  follow schema changes: it reads field 1 and skips the rest, so a renumbered field would show up
  as an empty configuration. That would be refused as "no state", not read as wrong data.
- Harder to change later: the change feed descriptions now carry definition fragments. They are
  untrusted text and are cleaned like every other digest field.

## Revisit if
The demo upgrades flagd past v0.16.0 and the evaluation or OFREP API starts returning definitions
over HTTP. Or the parity check of slice 7 shows a flag toggle that the watcher missed, or one
recorded more than once.
