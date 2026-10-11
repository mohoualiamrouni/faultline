"""The live `TelemetryBackend`: the running demo's Prometheus, Jaeger and OpenSearch, and the
Postgres change feed the flag watcher writes (M1 plan slice 6c).

Each reader owns one HTTP client with explicit timeouts and no environment proxy
(`live/http.py`). Every read is bounded by the reader: Prometheus by the 11,000-step rule,
Jaeger by `searchDepth` per service, OpenSearch by `MAX_PAGES` pages. `status.upstream` is a
stub in M1 (the milestone allows it): it answers `unknown` without a network call.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal, Protocol

import httpx2
from sqlalchemy.ext.asyncio import AsyncEngine

from faultline.config.settings import Settings
from faultline.domain.base import TimeWindow
from faultline.domain.calls import KpiMetric, LogLevel
from faultline.ledger.changes import PostgresChangeFeed
from faultline.observability.logging import get_logger
from faultline.telemetry.live import http
from faultline.telemetry.live.jaeger import JaegerReader
from faultline.telemetry.live.opensearch import OpenSearchReader
from faultline.telemetry.live.prometheus import PrometheusReader
from faultline.telemetry.types import (
    ChangeEvent,
    LogPage,
    Series,
    SpanRecord,
    TopologyEdge,
    UpstreamStatus,
)

_log = get_logger(__name__)


class ChangeFeed(Protocol):
    """What the live backend reads changes from: `PostgresChangeFeed` (the flag watcher's store),
    or a list in tests. Returns exactly `types.select_changes` on its rows."""

    async def list(
        self, window: TimeWindow, *, service: str | None = None
    ) -> list[ChangeEvent]: ...


@dataclass
class LiveBackend:
    prometheus: PrometheusReader
    jaeger: JaegerReader
    opensearch: OpenSearchReader
    changes: ChangeFeed
    identity: str
    clients: Sequence[httpx2.AsyncClient] = ()

    @property
    def mode(self) -> Literal["live", "replay"]:
        return "live"

    @property
    def snapshot_id(self) -> str | None:
        return None

    @property
    def cache_identity(self) -> str:
        return self.identity

    async def query_series(
        self, metric: KpiMetric, window: TimeWindow, service: str | None = None
    ) -> list[Series]:
        return await self.prometheus.query_series(metric, window, service)

    async def find_spans(
        self,
        window: TimeWindow,
        *,
        service: str | None = None,
        errors_only: bool = False,
        limit: int,
    ) -> list[SpanRecord]:
        return await self.jaeger.find_spans(
            window, service=service, errors_only=errors_only, limit=limit
        )

    async def get_trace(self, trace_id: str) -> list[SpanRecord]:
        return await self.jaeger.get_trace(trace_id)

    async def search_logs(
        self,
        window: TimeWindow,
        *,
        service: str | None = None,
        min_severity: LogLevel | None = None,
        text: str | None = None,
        limit: int,
    ) -> LogPage:
        return await self.opensearch.search_logs(
            window, service=service, min_severity=min_severity, text=text, limit=limit
        )

    async def list_changes(
        self, window: TimeWindow, *, service: str | None = None
    ) -> list[ChangeEvent]:
        return await self.changes.list(window, service=service)

    async def topology(self, window: TimeWindow) -> list[TopologyEdge]:
        return await self.jaeger.topology(window)

    async def upstream_status(self, provider: str, status_url: str) -> UpstreamStatus:
        _log.info("upstream_status_stub", provider=provider)
        return UpstreamStatus(provider=provider, indicator="unknown", incidents=())

    async def aclose(self) -> None:
        for client in self.clients:
            await client.aclose()


def identity(settings: Settings) -> str:
    """What the data behind a live backend is: the endpoints. Part of every cache key, so a
    result cached against one demo is never served for another (security review of slice 3,
    finding 5); live results also expire after `LIVE_CACHE_TTL`."""
    return "live:" + "|".join(
        str(url).rstrip("/")
        for url in (settings.prometheus_url, settings.jaeger_url, settings.opensearch_url)
    )


def open_live_backend(
    settings: Settings,
    engine: AsyncEngine,
    transport: httpx2.AsyncBaseTransport | None = None,
) -> LiveBackend:
    """A live backend over the configured endpoints; close it with `aclose`."""
    prometheus = http.client(str(settings.prometheus_url), transport=transport)
    jaeger = http.client(str(settings.jaeger_url), transport=transport)
    opensearch = http.client(str(settings.opensearch_url), transport=transport)
    return LiveBackend(
        prometheus=PrometheusReader(prometheus),
        jaeger=JaegerReader(jaeger),
        opensearch=OpenSearchReader(opensearch),
        changes=PostgresChangeFeed(engine),
        identity=identity(settings),
        clients=(prometheus, jaeger, opensearch),
    )
