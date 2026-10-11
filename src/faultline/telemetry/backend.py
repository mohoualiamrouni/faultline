"""The `TelemetryBackend` protocol: what every live and replay backend answers (SPEC 4.2).

Agents cannot tell the modes apart: tools call only these methods and build digests only from the
canonical types in `faultline.telemetry.types`. The contract every implementation keeps:
- windows are aware UTC; series windows are inclusive at both ends on the catalog grid (they are
  aligned with `metric_catalog.align` first), event windows are half-open `[start, end)`;
- results come in the canonical order stated on each method, so equal data gives equal lists;
- a window outside the data raises `WindowOutsideSnapshot` in replay mode; an unreachable backend
  raises `BackendUnavailable`, which the tool layer turns into evidence (SPEC 11);
- values a model wrote (service, text, trace id) are passed as bound parameters, never inside a
  query string (security review of slice 1).
"""

from typing import Literal, Protocol

from faultline.domain.base import TimeWindow
from faultline.domain.calls import KpiMetric, LogLevel
from faultline.telemetry.types import (
    ChangeEvent,
    LogPage,
    Series,
    SpanRecord,
    TopologyEdge,
    UpstreamStatus,
)


class TelemetryBackend(Protocol):
    @property
    def mode(self) -> Literal["live", "replay"]: ...

    @property
    def snapshot_id(self) -> str | None:
        """The snapshot a replay backend reads; None in live mode."""
        ...

    @property
    def cache_identity(self) -> str:
        """What the data behind this backend is: two backends with the same identity return the
        same results. Replay: the snapshot id and the hash of its manifest; live: the endpoints
        and tenant (slice 6). Part of every cache key (security review of slice 3, finding 5)."""
        ...

    async def query_series(
        self, metric: KpiMetric, window: TimeWindow, service: str | None = None
    ) -> list[Series]:
        """One catalog metric over the aligned window, one series per service (all services when
        `service` is None). Ordered by service; points by time."""
        ...

    async def find_spans(
        self,
        window: TimeWindow,
        *,
        service: str | None = None,
        errors_only: bool = False,
        limit: int,
    ) -> list[SpanRecord]:
        """Spans that start in the window, from the kept traces only (`sampling.select_traces`).
        Ordered by (start time, trace id, span id); at most `limit`."""
        ...

    async def get_trace(self, trace_id: str) -> list[SpanRecord]:
        """Every span of one trace, ordered by (start time, span id). Empty when unknown."""
        ...

    async def search_logs(
        self,
        window: TimeWindow,
        *,
        service: str | None = None,
        min_severity: LogLevel | None = None,
        text: str | None = None,
        limit: int,
    ) -> LogPage:
        """Log records in the window; `text` matches as a substring of the body, both lowercased
        (DuckDB `lower`, Python `str.lower`). Ordered by (time, service, body); at most `limit`.
        `complete` is False when a live backend hit its scan bound first (`LogPage`)."""
        ...

    async def list_changes(
        self, window: TimeWindow, *, service: str | None = None
    ) -> list[ChangeEvent]:
        """Changes whose time interval overlaps the window; with `service`, the changes of that
        service plus changes attached to no service (a flag can affect any service). Ordered by
        (latest time, id)."""
        ...

    async def topology(self, window: TimeWindow) -> list[TopologyEdge]:
        """The service graph of the traces inside `window` (the tools pass the control window).
        Ordered by (caller, callee). A snapshot records the graph of its control window only, and
        replay refuses any other window with `WindowOutsideSnapshot`."""
        ...

    async def upstream_status(self, provider: str, status_url: str) -> UpstreamStatus:
        """Status of one external provider, read from `status_url`, a URL the tool layer takes
        from its fixed provider table (never from a model); indicator `unknown` when none was
        recorded."""
        ...
