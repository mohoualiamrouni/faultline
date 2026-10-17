"""Replay backend: the `TelemetryBackend` protocol over a recorded snapshot (SPEC 4.2, 5.5).

Opening a snapshot verifies what the agent side may see of it (`load_snapshot_data`: id,
manifest, file hashes, all on bytes read once; never `case.yaml`, ADR 0010) and refuses one
recorded with another metric catalog (`SnapshotCatalogMismatch`, M1 plan condition 1). The limits
of every read are the extents `meta.json` records. The verified Parquet bytes are decoded by
pyarrow, their schema checked exactly, and the tables handed to DuckDB in memory: DuckDB never
opens a path.

The DuckDB connection is locked from the moment it is created (security review of slice 2):
external access, extension loading and installing, community extensions and every later setting
change are disabled, and it gets a memory cap, two threads and no spill directory. Only the fixed
statements in `_STATEMENTS` ever run, with bound parameters; every read has a row cap. Time is
stored as integer epoch microseconds, so no session time zone takes part in a comparison.

DuckDB calls are synchronous; each query runs in a worker thread on its own cursor, so the event
loop is not blocked and concurrent calls do not share a cursor. Rows that fail conversion (a crafted
snapshot) raise `SnapshotError` with a fixed message, never the row's content.
"""

import asyncio
import json
import re
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Final, Literal

import duckdb
from pydantic import ValidationError

from faultline.domain.base import TimeWindow
from faultline.domain.calls import KpiMetric, LogLevel
from faultline.domain.errors import (
    SnapshotCatalogMismatch,
    SnapshotError,
    ToolError,
    WindowOutsideSnapshot,
)
from faultline.security.redaction import redactor
from faultline.telemetry.metric_catalog import STEP, align, catalog_sha256
from faultline.telemetry.snapshot import parquet
from faultline.telemetry.snapshot.format import LOGS_FILE, METRICS_FILE, TRACES_FILE
from faultline.telemetry.snapshot.store import SnapshotData, load_snapshot_data
from faultline.telemetry.timeparse import EPOCH
from faultline.telemetry.types import (
    LOG_LEVELS,
    ChangeEvent,
    LogPage,
    LogRecord,
    Series,
    SeriesPoint,
    SpanRecord,
    TopologyEdge,
    UpstreamStatus,
    select_changes,
)

_US: Final = timedelta(microseconds=1)
MAX_LIMIT: Final = 1000  # spans or log lines per call; the tools ask for far fewer
MAX_TRACE_SPANS: Final = 5000
MAX_SERIES_ROWS: Final = 200_000  # one metric, 25 services, 24 h at 15 s: 144,000 points
_TRACE_ID: Final = re.compile(r"[0-9a-f]{32}")

DUCKDB_CONFIG: Final[dict[str, str | bool | int | float | list[str]]] = {
    "enable_external_access": False,
    "autoload_known_extensions": False,
    "autoinstall_known_extensions": False,
    "allow_community_extensions": False,
    "memory_limit": "512MB",
    "threads": 2,
    "max_temp_directory_size": "0B",
    "lock_configuration": True,
}

_SERIES = (
    "SELECT service, ts_us, value FROM metrics"
    " WHERE metric = $metric AND ts_us BETWEEN $start AND $end"
    " AND ($service IS NULL OR service = $service)"
    " ORDER BY service, ts_us LIMIT $limit"
)
_SPANS = (
    "SELECT * FROM spans WHERE start_us >= $start AND start_us < $end"
    " AND ($service IS NULL OR service = $service)"
    " AND (NOT $errors_only OR status_code = 'error')"
    " ORDER BY start_us, trace_id, span_id LIMIT $limit"
)
_TRACE = "SELECT * FROM spans WHERE trace_id = $trace_id ORDER BY start_us, span_id LIMIT $limit"
_LOGS = (
    "SELECT ts_us, service, severity, body, attrs_json, trace_id FROM logs"
    " WHERE ts_us >= $start AND ts_us < $end"
    " AND ($service IS NULL OR service = $service)"
    " AND list_contains($levels, severity)"
    # A substring test, not LIKE: `%` and `_` in the text are plain characters.
    " AND ($text IS NULL OR strpos(lower(body), lower($text)) > 0)"
    " ORDER BY ts_us, service, body LIMIT $limit"
)
_STATEMENTS: Final = frozenset({_SERIES, _SPANS, _TRACE, _LOGS})
_LOADS: Final = (
    ("metrics", METRICS_FILE,
     "CREATE TABLE metrics AS SELECT epoch_us(ts) AS ts_us, metric, service, value FROM staged"),
    ("traces", TRACES_FILE,
     "CREATE TABLE spans AS SELECT trace_id, span_id, parent_span_id, service, operation,"
     " epoch_us(start_ts) AS start_us, duration_ms, status_code, attrs_json FROM staged"),
    ("logs", LOGS_FILE,
     "CREATE TABLE logs AS SELECT epoch_us(ts) AS ts_us, service, severity, body, attrs_json,"
     " trace_id FROM staged"),
)  # fmt: skip


def _to_us(value: datetime) -> int:
    return (value - EPOCH) // _US


def _from_us(value: int) -> datetime:
    return EPOCH + timedelta(microseconds=value)


class ReplayBackend:
    def __init__(self, snapshot: SnapshotData, *, catalog_sha: str | None = None) -> None:
        expected = catalog_sha if catalog_sha is not None else catalog_sha256()
        if snapshot.meta.metric_catalog_sha256 != expected:
            raise SnapshotCatalogMismatch(
                f"snapshot {snapshot.meta.snapshot_id} was recorded with another metric catalog;"
                " re-record it"
            )
        redactor(snapshot.meta.redaction_version)  # UnknownRedactionVersion if not in this build
        self._snapshot = snapshot
        self._db = _load(snapshot)

    @classmethod
    def open(cls, cases_dir: Path, snapshot_id: str) -> "ReplayBackend":
        return cls(load_snapshot_data(cases_dir, snapshot_id))

    @property
    def mode(self) -> Literal["live", "replay"]:
        return "replay"

    @property
    def snapshot_id(self) -> str | None:
        return self._snapshot.meta.snapshot_id

    @property
    def cache_identity(self) -> str:
        """The snapshot id and the hash of what this backend reads: the data part of the
        manifest, extents included, and the data files' hashes. Two snapshots that differ in
        either never share a cache entry."""
        return f"replay:{self._snapshot.meta.snapshot_id}:{self._snapshot.identity}"

    @property
    def snapshot(self) -> SnapshotData:
        return self._snapshot

    def close(self) -> None:
        self._db.close()

    async def query_series(
        self, metric: KpiMetric, window: TimeWindow, service: str | None = None
    ) -> list[Series]:
        history = self._snapshot.meta.extents.metrics
        _require_inside(window, history, "history")
        grid = align(window, STEP)
        start, end = max(grid.start, history.start), min(grid.end, history.end)
        rows = await self._query(
            _SERIES,
            {
                "metric": metric,
                "start": _to_us(start),
                "end": _to_us(end),
                "service": service,
                "limit": MAX_SERIES_ROWS + 1,
            },
        )
        if len(rows) > MAX_SERIES_ROWS:
            raise ToolError(f"more than {MAX_SERIES_ROWS} points; narrow the window or service")

        step_us = STEP // _US

        def convert() -> list[Series]:
            grouped: dict[str, list[SeriesPoint]] = {}
            for name, ts_us, value in rows:
                if ts_us % step_us:  # one point per step: a denser series is a corrupted snapshot
                    raise ValueError("series point off the catalog grid")
                grouped.setdefault(name, []).append(SeriesPoint(ts=_from_us(ts_us), value=value))
            return [
                Series(metric=metric, service=name, points=tuple(points))
                for name, points in grouped.items()
            ]

        return self._convert(METRICS_FILE, convert)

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
            _SPANS,
            {
                "start": _to_us(window.start),
                "end": _to_us(window.end),
                "service": service,
                "errors_only": errors_only,
                "limit": _checked_limit(limit),
            },
        )
        return self._convert(TRACES_FILE, lambda: [_span(row) for row in rows])

    async def get_trace(self, trace_id: str) -> list[SpanRecord]:
        if not _TRACE_ID.fullmatch(trace_id):
            raise ToolError("a trace id is 32 lowercase hexadecimal characters")
        rows = await self._query(_TRACE, {"trace_id": trace_id, "limit": MAX_TRACE_SPANS})
        return self._convert(TRACES_FILE, lambda: [_span(row) for row in rows])

    async def search_logs(
        self,
        window: TimeWindow,
        *,
        service: str | None = None,
        min_severity: LogLevel | None = None,
        text: str | None = None,
        limit: int,
    ) -> LogPage:
        self._require_events(window)
        levels = list(LOG_LEVELS[LOG_LEVELS.index(min_severity) :] if min_severity else LOG_LEVELS)
        rows = await self._query(
            _LOGS,
            {
                "start": _to_us(window.start),
                "end": _to_us(window.end),
                "service": service,
                "levels": levels,
                "text": text,
                "limit": _checked_limit(limit),
            },
        )

        def convert() -> LogPage:
            return LogPage(
                records=tuple(
                    LogRecord(
                        ts=_from_us(ts_us),
                        service=name,
                        severity=severity,
                        body=body,
                        attrs=json.loads(attrs),
                        trace_id=trace_id,
                    )
                    for ts_us, name, severity, body, attrs, trace_id in rows
                )
            )

        return self._convert(LOGS_FILE, convert)

    async def list_changes(
        self, window: TimeWindow, *, service: str | None = None
    ) -> list[ChangeEvent]:
        _require_inside(window, self._snapshot.meta.extents.metrics, "history")
        return select_changes(self._snapshot.changes, window, service)

    async def topology(self, window: TimeWindow) -> list[TopologyEdge]:
        if window != self._snapshot.meta.extents.topology:
            raise WindowOutsideSnapshot(
                "the snapshot records the service graph of one alert's reference window only"
            )
        return list(self._snapshot.topology)

    async def upstream_status(self, provider: str, status_url: str) -> UpstreamStatus:
        for status in self._snapshot.status:
            if status.provider == provider:
                return status
        return UpstreamStatus(provider=provider, indicator="unknown", incidents=())

    def _require_events(self, window: TimeWindow) -> None:
        _require_inside(window, self._snapshot.meta.extents.events, "event")

    def _convert[T](self, name: str, convert: Callable[[], T]) -> T:
        try:
            return convert()
        except (ValidationError, ValueError, RecursionError) as error:
            raise SnapshotError(
                f"snapshot {self._snapshot.meta.snapshot_id}: {name} has an invalid row"
            ) from error

    async def _query(self, sql: str, parameters: dict[str, Any]) -> list[tuple[Any, ...]]:
        if sql not in _STATEMENTS:
            raise ValueError("only the replay backend's fixed statements run")

        def run() -> list[tuple[Any, ...]]:
            with self._db.cursor() as cursor:
                return cursor.execute(sql, parameters).fetchall()

        return await asyncio.to_thread(run)


def _load(snapshot: SnapshotData) -> duckdb.DuckDBPyConnection:
    db = duckdb.connect(":memory:", config=dict(DUCKDB_CONFIG))
    try:
        for kind, name, statement in _LOADS:
            table = parquet.read_checked(snapshot.parquet[name], kind, name)
            db.register("staged", table)
            db.execute(statement)
            db.unregister("staged")
    except duckdb.Error as error:
        db.close()
        raise SnapshotError(
            f"snapshot {snapshot.meta.snapshot_id}: its tables could not be loaded"
        ) from error
    except SnapshotError:
        db.close()
        raise
    return db


def _checked_limit(limit: int) -> int:
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_LIMIT:
        raise ToolError(f"limit must be between 1 and {MAX_LIMIT}")
    return limit


def _require_inside(window: TimeWindow, covered: TimeWindow, name: str) -> None:
    """The tool layer cuts every window to ranges the snapshot covers (ADR 0010), so this refusal
    is a second layer; its text names no time of the snapshot, which could hint at the case."""
    if window.start < covered.start or window.end > covered.end:
        raise WindowOutsideSnapshot(f"the window reaches outside the recorded {name} data")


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
