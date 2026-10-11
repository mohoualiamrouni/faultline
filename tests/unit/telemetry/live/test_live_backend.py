"""The live backend wires each call to its reader, under the configured base URLs."""

from datetime import UTC, datetime, timedelta

import httpx2
import pytest
from sqlalchemy.ext.asyncio import create_async_engine

from faultline.config.settings import Settings
from faultline.domain.base import TimeWindow
from faultline.telemetry.backend import TelemetryBackend
from faultline.telemetry.live.backend import identity, open_live_backend

T0 = datetime(2026, 9, 27, 12, 0, tzinfo=UTC)


async def test_calls_reach_each_backend_under_its_base_url() -> None:
    seen: list[str] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        seen.append(f"{request.url.host}:{request.url.port}{request.url.path}")
        if request.url.path.endswith("/query_range"):
            return httpx2.Response(
                200, json={"status": "success", "data": {"resultType": "matrix", "result": []}}
            )
        if request.url.path.endswith("/point_in_time") and request.method == "POST":
            return httpx2.Response(200, json={"pit_id": "p"})
        if request.url.path == "/_search":
            return httpx2.Response(200, json={"hits": {"hits": []}})
        if request.url.path.endswith("/dependencies"):
            return httpx2.Response(200, json={"data": []})
        return httpx2.Response(200, json={})

    settings = Settings(_env_file=None)
    engine = create_async_engine("postgresql+psycopg://u:p@127.0.0.1:1/x")  # never connected
    live = open_live_backend(settings, engine, transport=httpx2.MockTransport(handle))
    backend: TelemetryBackend = live  # structural conformance, checked by mypy
    window = TimeWindow(start=T0, end=T0 + timedelta(minutes=5))
    try:
        assert await backend.query_series("rps", window) == []
        assert (await backend.search_logs(window, limit=5)).records == ()
        assert await backend.topology(window) == []
        status = await backend.upstream_status("stripe", "https://status.example")
    finally:
        await live.aclose()
        await engine.dispose()
    assert backend.mode == "live"
    assert backend.snapshot_id is None
    assert status.indicator == "unknown"
    assert seen == [
        "localhost:9090/api/v1/query_range",
        "localhost:9200/otel-logs-*/_search/point_in_time",
        "localhost:9200/_search",
        "localhost:9200/_search/point_in_time",
        "localhost:16686/jaeger/ui/api/dependencies",
    ]
    assert not any("status.example" in path for path in seen)


def test_identity_names_the_endpoints() -> None:
    settings = Settings(_env_file=None)
    assert identity(settings) == (
        "live:http://localhost:9090|http://localhost:16686/jaeger/ui|http://localhost:9200"
    )


async def test_a_body_that_trickles_in_hits_the_request_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Security review of slice 7, finding 2: the read timeout applies per chunk only."""
    import asyncio

    from faultline.domain.errors import BackendUnavailable
    from faultline.telemetry.live import http as live_http

    class Trickle(httpx2.AsyncByteStream):
        async def __aiter__(self):
            for _ in range(100):
                await asyncio.sleep(0.01)
                yield b" "

    async def handle(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, stream=Trickle())

    monkeypatch.setattr(live_http, "REQUEST_DEADLINE_SECONDS", 0.1)
    http = live_http.client("http://slow.test", transport=httpx2.MockTransport(handle))
    with pytest.raises(BackendUnavailable, match="timed out"):
        await live_http.request_json(http, "slow", "GET", "/")
    await http.aclose()
