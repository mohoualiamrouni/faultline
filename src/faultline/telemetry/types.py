"""Canonical results every telemetry backend returns, live or replay (SPEC 4.2).

Live and replay backends convert what they read into these types, and the tools build digests from
these types only. That is what makes parity possible: two backends that return equal objects give
equal digests. Every timestamp is aware UTC, every number finite, every object immutable.

Rows are returned in a canonical order, documented on each `TelemetryBackend` method, so equal data
gives equal lists whatever order a backend read it in.
"""

import itertools
from collections.abc import Iterable
from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from faultline.domain.base import Contract, TimeWindow
from faultline.domain.calls import KpiMetric, LogLevel
from faultline.domain.time import UtcDatetime

NonEmpty = Annotated[str, Field(min_length=1)]
LOG_LEVELS: tuple[LogLevel, ...] = ("trace", "debug", "info", "warn", "error", "fatal")


class SeriesPoint(Contract):
    ts: UtcDatetime
    value: float


class Series(Contract):
    """One catalog series (`metric` is a catalog name, not a PromQL expression) of one service."""

    metric: KpiMetric
    service: NonEmpty
    points: tuple[SeriesPoint, ...]

    @model_validator(mode="after")
    def _points_in_time_order(self) -> Self:
        if any(later.ts <= earlier.ts for earlier, later in itertools.pairwise(self.points)):
            raise ValueError("series points must be in strictly increasing time order")
        return self


class SpanRecord(Contract):
    """One span, with the fields SPEC 5.5 stores. Attribute values are text."""

    trace_id: Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
    span_id: Annotated[str, Field(pattern=r"^[0-9a-f]{16}$")]
    parent_span_id: Annotated[str, Field(pattern=r"^[0-9a-f]{16}$")] | None
    service: NonEmpty
    operation: str
    start_ts: UtcDatetime
    duration_ms: Annotated[float, Field(ge=0.0)]
    status_code: Literal["unset", "ok", "error"]
    attrs: dict[str, str]


class LogRecord(Contract):
    ts: UtcDatetime
    service: NonEmpty
    severity: LogLevel
    body: str
    attrs: dict[str, str]
    trace_id: Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")] | None


class LogPage(Contract):
    """What `search_logs` returns. `complete` is False when a live backend stopped reading at its
    scan bound before it could decide the first `limit` matches: later matches may be missing and
    the records are not what replay would return. Replay always reads the whole window."""

    records: tuple[LogRecord, ...]
    complete: bool = True


class ChangeEvent(Contract):
    """One change from the change feed: a flag variant, a deploy, a configuration change.

    The time of a change is an interval, not a point (M1 plan, condition 3): the flagd watcher
    knows a change happened after the previous message it received and before it received the
    notification. `observed_at` is when Faultline recorded it. The Verifier compares this interval
    with the onset of the symptoms.
    """

    id: Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")]
    kind: Literal["flag", "deploy", "config"]
    target: NonEmpty  # flag key, service or configuration item
    service: NonEmpty | None
    description: str
    author: str | None
    ts_earliest: UtcDatetime
    ts_latest: UtcDatetime
    observed_at: UtcDatetime

    @model_validator(mode="after")
    def _interval_is_ordered(self) -> Self:
        if not self.ts_earliest <= self.ts_latest <= self.observed_at:
            raise ValueError("a change needs ts_earliest <= ts_latest <= observed_at")
        return self


def select_changes(
    changes: Iterable[ChangeEvent], window: TimeWindow, service: str | None = None
) -> list[ChangeEvent]:
    """`TelemetryBackend.list_changes` over a list: the changes whose interval overlaps the window
    (with `service`, that service's and those attached to no service), ordered by (latest time,
    id), ids compared by code point. The Postgres change feed must return the same list. Pure."""
    return sorted(
        (
            change
            for change in changes
            if change.ts_earliest < window.end
            and change.ts_latest >= window.start
            and (service is None or change.service in (None, service))
        ),
        key=lambda change: (change.ts_latest, change.id),
    )


class TopologyEdge(Contract):
    caller: NonEmpty
    callee: NonEmpty
    calls: Annotated[int, Field(ge=0)]


class UpstreamStatus(Contract):
    """Public status of one external provider (Statuspage v2 JSON, SPEC 6.4.1)."""

    provider: NonEmpty
    indicator: Literal["none", "minor", "major", "critical", "unknown"]
    incidents: tuple[str, ...]


def halves(window: TimeWindow) -> tuple[TimeWindow, TimeWindow]:
    """The window cut at its middle, rounded down to the microsecond. Live readers split a
    window this way when one answer may be incomplete. Pure."""
    middle = window.start + (window.end - window.start) // 2
    return TimeWindow(start=window.start, end=middle), TimeWindow(start=middle, end=window.end)


def severity_from_number(number: int) -> LogLevel:
    """OpenTelemetry `SeverityNumber` (1 to 24) to a level. 0 (unspecified) counts as info. Pure."""
    if number <= 0:
        return "info"
    return LOG_LEVELS[min((number - 1) // 4, len(LOG_LEVELS) - 1)]


def severity_at_least(severity: LogLevel, minimum: LogLevel) -> bool:
    """True when `severity` is as severe as `minimum` or more. Pure."""
    return LOG_LEVELS.index(severity) >= LOG_LEVELS.index(minimum)
