"""Planted secrets go through the real path and never survive redaction (owner's decision 7).

The fixtures' blocking test (`tests/unit/telemetry/live/test_http_fixtures.py`) could not fail:
nothing it looks for reaches the backends. Here the positives are real. Records carrying planted
values are sent to the demo collector's OTLP receiver (through the demo proxy), read back from
OpenSearch by the live client, and then:
1. the raw values must be there: the source is real, nothing upstream removed them;
2. the body as the log tools store it (`digests.clean` with redaction version 3) and the
   attributes as a snapshot will store them (`Redactor.attrs`) must hold none of them.

Run with `make test-demo`; never in CI. No paid API. Skipped when the demo is not running.
"""

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import httpx2
import pytest
from ulid import ULID

from faultline.config.settings import Settings
from faultline.domain.base import TimeWindow
from faultline.ledger import db
from faultline.security.redaction import redactor
from faultline.telemetry.live.backend import LiveBackend, open_live_backend
from faultline.telemetry.types import LogRecord
from faultline.tools import digests
from tests.live.planted import SERVICE, Planted, otlp_logs, planted_batch

pytestmark = [pytest.mark.live, pytest.mark.demo]

# The demo proxy routes /otlp-http/ to the collector's OTLP/HTTP receiver (envoy.tmpl.yaml).
COLLECTOR_OTLP_HTTP = "http://127.0.0.1:8080/otlp-http/v1/logs"
ARRIVAL_TIMEOUT_S = 60.0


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


async def _send(batch: list[Planted], at: datetime, run_id: str) -> None:
    try:
        async with httpx2.AsyncClient(timeout=10.0, trust_env=False) as client:
            response = await client.post(COLLECTOR_OTLP_HTTP, json=otlp_logs(batch, at, run_id))
    except httpx2.HTTPError:
        pytest.skip("the demo collector's OTLP receiver does not answer (`make demo-up`)")
    assert response.status_code == 200, response.text[:200]


async def _read_back(backend: LiveBackend, at: datetime, run_id: str, n: int) -> list[LogRecord]:
    window = TimeWindow(start=at - timedelta(seconds=5), end=at + timedelta(seconds=5))
    deadline = asyncio.get_running_loop().time() + ARRIVAL_TIMEOUT_S
    while True:
        page = await backend.search_logs(window, service=SERVICE, limit=1000)
        mine = [r for r in page.records if r.attrs.get("faultline.run_id") == run_id]
        if len(mine) >= n or asyncio.get_running_loop().time() > deadline:
            return mine
        await asyncio.sleep(2.0)


async def test_planted_values_arrive_raw_and_never_survive_redaction(
    backend: LiveBackend,
) -> None:
    run_id = str(ULID())
    batch = planted_batch(seed=int(ULID().timestamp * 1000))
    at = datetime.now(UTC).replace(microsecond=0)
    await _send(batch, at, run_id)
    records = await _read_back(backend, at, run_id, len(batch))

    # 1. The source is real: every planted record arrived, values intact.
    assert len(records) == len(batch), f"{len(records)} of {len(batch)} records arrived"
    by_category = {r.attrs["faultline.category"]: r for r in records}
    assert set(by_category) == {item.category for item in batch}
    raw_text = "\n".join(r.body + " " + " ".join(r.attrs.values()) for r in records)
    assert all(item.value in raw_text for item in batch), "a planted value was lost upstream"

    # 2. Redaction version 3, as the log tools and the snapshot exporter apply it.
    rules = redactor("3")
    survivors = []
    for record in records:
        stored = (
            digests.clean(record.body, rules) + " " + " ".join(rules.attrs(record.attrs).values())
        )
        survivors += [record.attrs["faultline.category"] for item in batch if item.value in stored]
    assert not survivors, f"planted values survived redaction: {sorted(set(survivors))}"
