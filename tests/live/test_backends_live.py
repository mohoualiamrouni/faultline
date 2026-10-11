"""Each live backend answers against the running OpenTelemetry Demo (M1 plan slice 6c).

Run with `make test-demo` after `make demo-up`; never in CI (markers `live` and `demo`). No paid
API. Skipped when the demo's Jaeger does not answer on `JAEGER_URL`. The windows end now
and reach back far enough for the load generator to have produced traffic.
"""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import httpx2
import pytest

from faultline.config.settings import Settings
from faultline.domain.base import TimeWindow
from faultline.ledger import db
from faultline.telemetry.live.backend import LiveBackend, open_live_backend
from faultline.telemetry.live.flagd import FlagdClient
from faultline.telemetry.live.flagd_sync import FlagdSyncClient
from faultline.telemetry.live.http import client

pytestmark = [pytest.mark.live, pytest.mark.demo]


def _recent(minutes: int) -> TimeWindow:
    end = datetime.now(UTC)
    return TimeWindow(start=end - timedelta(minutes=minutes), end=end)


@pytest.fixture(autouse=True)
async def demo_running() -> None:
    settings = Settings()
    try:
        async with httpx2.AsyncClient(timeout=3.0, trust_env=False) as probe:
            # Jaeger, not Prometheus: Faultline's own stack (`make up`) runs a Prometheus too.
            await probe.get(f"{str(settings.jaeger_url).rstrip('/')}/api/v3/services")
    except httpx2.HTTPError:
        pytest.skip("the demo is not running (`make demo-up`)")


@pytest.fixture
async def backend() -> AsyncIterator[LiveBackend]:
    settings = Settings()
    engine = db.create_engine(settings)
    live = open_live_backend(settings, engine)
    try:
        yield live
    finally:
        await live.aclose()
        await engine.dispose()


async def test_prometheus_returns_checkout_rps(backend: LiveBackend) -> None:
    series = await backend.query_series("rps", _recent(15))
    assert "checkout" in {entry.service for entry in series}


async def test_jaeger_under_its_base_path(backend: LiveBackend) -> None:
    services = await backend.jaeger.services()
    assert "checkout" in services
    spans = await backend.find_spans(_recent(5), service="checkout", limit=50)
    assert spans
    trace = await backend.get_trace(spans[0].trace_id)
    assert any(span.span_id == spans[0].span_id for span in trace)
    assert await backend.topology(_recent(30))


async def test_opensearch_finds_product_catalog_logs(backend: LiveBackend) -> None:
    """Audit, OpenSearch MAJOR 1: an exact term on the analyzed field matched nothing."""
    page = await backend.search_logs(_recent(15), service="product-catalog", limit=20)
    assert page.complete
    assert page.records
    assert {record.service for record in page.records} == {"product-catalog"}


async def test_change_feed_answers(backend: LiveBackend) -> None:
    await backend.list_changes(_recent(60))


async def test_flagd_sync_and_event_stream() -> None:
    settings = Settings()
    sync = FlagdSyncClient(settings.flagd_sync_address)
    try:
        definitions = await sync.fetch_all()
    finally:
        await sync.close()
    assert "productCatalogFailure" in definitions
    assert definitions["productCatalogFailure"].targeting is not None
    async with client(str(settings.flagd_url)) as http:
        stream = FlagdClient(http).events()
        first = await anext(stream)
        await stream.aclose()
    assert first.type == "provider_ready"
