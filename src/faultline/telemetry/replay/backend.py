"""Replay backend: the `TelemetryBackend` protocol over a recorded snapshot (SPEC 4.2, 5.5).

Opening a snapshot verifies it (`load_snapshot`: id, manifest, file hashes) and refuses one
recorded with another metric catalog (`SnapshotCatalogMismatch`, M1 plan condition 1). The Parquet
files are then loaded into an in-memory DuckDB database, and the connection is locked down before
any query runs: external access disabled (no file, no network) and configuration locked, so no
later statement can re-enable it. Time is stored as integer epoch microseconds, so no session time
zone takes part in a comparison. Every query uses bound parameters.

DuckDB calls are synchronous; each query runs in a worker thread on its own cursor, so the event
loop is not blocked and concurrent calls do not share a cursor.
"""

import asyncio
import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Final, Literal

import duckdb

from faultline.domain.base import TimeWindow
from faultline.domain.calls import KpiMetric, LogLevel
from faultline.domain.errors import SnapshotCatalogMismatch, WindowOutsideSnapshot
from faultline.telemetry.metric_catalog import STEP, align, catalog_sha256
from faultline.telemetry.snapshot.format import LOGS_FILE, METRICS_FILE, TRACES_FILE
from faultline.telemetry.snapshot.store import LoadedSnapshot, load_snapshot
from faultline.telemetry.timeparse import EPOCH
from faultline.telemetry.types import (
    LOG_LEVELS,
    ChangeEvent,
    LogRecord,
    Series,
    SeriesPoint,
    SpanRecord,
    TopologyEdge,
    UpstreamStatus,
)

_US: Final = timedelta(microseconds=1)


def _to_us(value: datetime) -> int:
    return (value - EPOCH) // _US


def _from_us(value: int) -> datetime:
    return EPOCH + timedelta(microseconds=value)


class ReplayBackend:
    def __init__(self, snapshot: LoadedSnapshot, *, catalog_sha: str | None = None) -> None:
        expected = catalog_sha if catalog_sha is not None else catalog_sha256()
        if snapshot.meta.metric_catalog_sha256 != expected:
            raise SnapshotCatalogMismatch(
                f"snapshot {snapshot.meta.snapshot_id} was recorded with another metric catalog;"
                " re-record it"
            )
        self._snapshot = snapshot
        self._db = _load(snapshot.directory)

    @classmethod
    def open(cls, cases_dir: Path, snapshot_id: str) -> "ReplayBackend":
        return cls(load_snapshot(cases_dir, snapshot_id))

    @property
    def mode(self) -> Literal["live", "replay"]:
        return "replay"

    @property
    def snapshot_id(self) -> str | None:
        return self._snapshot.meta.snapshot_id

    @property
    def snapshot(self) -> LoadedSnapshot:
        return self._snapshot

    def close(self) -> None:
        self._db.close()

    async def query_series(
        self, metric: KpiMetric, window: TimeWindow, service: str | None = None
    ) -> list[Series]:
        history = self._snapshot.case.windows.history
        _require_inside(window, history, "history")
        grid = align(window, STEP)
        start, end = max(grid.start, history.start), min(grid.end, history.end)
        rows = await self._query(
            "SELECT service, ts_us, value FROM metrics"
            " WHERE metric = $metric AND ts_us BETWEEN $start AND $end"
            " AND ($service IS NULL OR service = $service)"
            " ORDER BY service, ts_us",
            {"metric": metric, "start": _to_us(start), "end": _to_us(end), "service": service},
        )
        grouped: dict[str, list[SeriesPoint]] = {}
        for name, ts_us, value in rows:
            grouped.setdefault(name, []).append(SeriesPoint(ts=_from_us(ts_us), value=value))
        return [
            Series(metric=metric, service=name, points=tuple(points))
            for name, points in grouped.items()
        ]

    async def find_spans(
        self,
        window: TimeWindow,
        *,
        service: str | None = None,
        errors_only: bool = False,
        limit: int,
    ) -> list[SpanRecord]:
        self._require_events(window)
        rows = await self._query(
            "SELECT * FROM spans WHERE start_us >= $start AND start_us < $end"
            " AND ($service IS NULL OR service = $service)"
            " AND (NOT $errors_only OR status_code = 'error')"
            " ORDER BY start_us, trace_id, span_id LIMIT $limit",
            {
                "start": _to_us(window.start),
                "end": _to_us(window.end),
                "service": service,
                "errors_only": errors_only,
                "limit": limit,
            },
        )
        return [_span(row) for row in rows]

    async def get_trace(self, trace_id: str) -> list[SpanRecord]:
        rows = await self._query(
            "SELECT * FROM spans WHERE trace_id = $trace_id ORDER BY start_us, span_id",
            {"trace_id": trace_id},
        )
        return [_span(row) for row in rows]

    async def search_logs(
        self,
        window: TimeWindow,
        *,
        service: str | None = None,
        min_severity: LogLevel | None = None,
        text: str | None = None,
        limit: int,
    ) -> list[LogRecord]:
        self._require_events(window)
        levels = list(LOG_LEVELS[LOG_LEVELS.index(min_severity) :] if min_severity else LOG_LEVELS)
        rows = await self._query(
            "SELECT ts_us, service, severity, body, attrs_json, trace_id FROM logs"
            " WHERE ts_us >= $start AND ts_us < $end"
            " AND ($service IS NULL OR service = $service)"
            " AND list_contains($levels, severity)"
            # A substring test, not LIKE: `%` and `_` in the text are plain characters.
            " AND ($text IS NULL OR strpos(lower(body), lower($text)) > 0)"
            " ORDER BY ts_us, service, body LIMIT $limit",
            {
                "start": _to_us(window.start),
                "end": _to_us(window.end),
                "service": service,
                "levels": levels,
                "text": text,
                "limit": limit,
            },
        )
        return [
            LogRecord(
                ts=_from_us(ts_us),
                service=name,
                severity=severity,
                body=body,
                attrs=json.loads(attrs),
                trace_id=trace_id,
            )
            for ts_us, name, severity, body, attrs, trace_id in rows
        ]

    async def list_changes(
        self, window: TimeWindow, *, service: str | None = None
    ) -> list[ChangeEvent]:
        _require_inside(window, self._snapshot.case.windows.history, "history")
        return [
            change
            for change in self._snapshot.changes
            if change.ts_earliest < window.end
            and change.ts_latest >= window.start
            and (service is None or change.service in (None, service))
        ]

    async def topology(self) -> list[TopologyEdge]:
        return list(self._snapshot.topology)

    async def upstream_status(self, provider: str) -> UpstreamStatus:
        for status in self._snapshot.status:
            if status.provider == provider:
                return status
        return UpstreamStatus(provider=provider, indicator="unknown", incidents=())

    def _require_events(self, window: TimeWindow) -> None:
        _require_inside(window, self._snapshot.case.windows.event_window, "event")

    async def _query(self, sql: str, parameters: dict[str, Any]) -> list[tuple[Any, ...]]:
        def run() -> list[tuple[Any, ...]]:
            with self._db.cursor() as cursor:
                return cursor.execute(sql, parameters).fetchall()

        return await asyncio.to_thread(run)


def _load(directory: Path) -> duckdb.DuckDBPyConnection:
    db = duckdb.connect(":memory:")
    db.execute(
        "CREATE TABLE metrics AS SELECT epoch_us(ts) AS ts_us, metric, service, value"
        " FROM read_parquet($path)",
        {"path": str(directory / METRICS_FILE)},
    )
    db.execute(
        "CREATE TABLE spans AS SELECT trace_id, span_id, parent_span_id, service, operation,"
        " epoch_us(start_ts) AS start_us, duration_ms, status_code, attrs_json"
        " FROM read_parquet($path)",
        {"path": str(directory / TRACES_FILE)},
    )
    db.execute(
        "CREATE TABLE logs AS SELECT epoch_us(ts) AS ts_us, service, severity, body, attrs_json,"
        " trace_id FROM read_parquet($path)",
        {"path": str(directory / LOGS_FILE)},
    )
    # From here on the database can read nothing but the tables above.
    db.execute("SET enable_external_access = false")
    db.execute("SET lock_configuration = true")
    return db


def _require_inside(window: TimeWindow, covered: TimeWindow, name: str) -> None:
    if window.start < covered.start or window.end > covered.end:
        raise WindowOutsideSnapshot(
            f"window {window.start.isoformat()} to {window.end.isoformat()} is outside the"
            f" snapshot's {name} window ({covered.start.isoformat()} to {covered.end.isoformat()})"
        )


def _span(row: tuple[Any, ...]) -> SpanRecord:
    trace_id, span_id, parent, service, operation, start_us, duration, status, attrs = row
    return SpanRecord(
        trace_id=trace_id,
        span_id=span_id,
        parent_span_id=parent,
        service=service,
        operation=operation,
        start_ts=_from_us(start_us),
        duration_ms=duration,
        status_code=status,
        attrs=json.loads(attrs),
    )
