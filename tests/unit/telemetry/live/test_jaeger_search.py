"""The complete Jaeger search (M1 slice 7, ADR 0006): saturated answers are split until every
trace of the window is read, within bounds; `get_trace` and `topology` read what replay reads."""

import hashlib
from datetime import UTC, datetime, timedelta

import pytest

from faultline.domain.base import TimeWindow
from faultline.domain.errors import BackendUnavailable
from faultline.telemetry.live import jaeger
from faultline.telemetry.live.jaeger import JaegerReader
from faultline.telemetry.sampling import keep_trace
from faultline.telemetry.types import SpanRecord, halves
from tests.fixtures.fake_demo import FakeDemo

T0 = datetime(2026, 10, 11, 12, 0, tzinfo=UTC)
WINDOW = TimeWindow(start=T0, end=T0 + timedelta(minutes=1))


def _trace_id(index: int) -> str:
    return hashlib.sha256(f"t{index}".encode()).hexdigest()[:32]


def _root(
    index: int, start: datetime, *, service: str = "frontend", error: bool = False
) -> SpanRecord:
    return SpanRecord(
        trace_id=_trace_id(index),
        span_id=hashlib.sha256(f"s{index}".encode()).hexdigest()[:16],
        parent_span_id=None,
        service=service,
        operation="GET /",
        start_ts=start,
        duration_ms=1.0,
        status_code="error" if error else "ok",
        attrs={},
    )


def _reader(spans: list[SpanRecord]) -> tuple[JaegerReader, FakeDemo]:
    demo = FakeDemo.from_contents(spans=spans)
    return demo.live_backend().jaeger, demo


def _searches(demo: FakeDemo) -> int:
    return sum(r.url.path.endswith("/api/v3/traces") for r in demo.requests)


async def test_a_busy_window_is_read_completely() -> None:
    """250 error traces in one minute: one answer would hold only 100."""
    spans = [_root(i, T0 + timedelta(milliseconds=200 * i), error=True) for i in range(250)]
    reader, demo = _reader(spans)
    found = await reader.find_spans(WINDOW, service="frontend", errors_only=False, limit=1000)
    assert {span.trace_id for span in found} == {span.trace_id for span in spans}
    assert _searches(demo) > 3  # split: the first answer was saturated


async def test_without_a_service_every_service_is_read_completely() -> None:
    spans = [
        _root(i, T0 + timedelta(milliseconds=100 * i), service=f"svc-{i % 3}", error=True)
        for i in range(450)
    ]
    reader, _ = _reader(spans)
    found = await reader.search(WINDOW)
    assert len({span.trace_id for span in found}) == 450


async def test_a_window_that_cannot_be_split_is_refused() -> None:
    spans = [_root(i, T0 + timedelta(seconds=1), error=True) for i in range(jaeger.SEARCH_DEPTH)]
    reader, _ = _reader(spans)
    with pytest.raises(BackendUnavailable, match="cannot all be read"):
        await reader.find_spans(WINDOW, service="frontend", errors_only=False, limit=10)


async def test_the_number_of_requests_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(jaeger, "MAX_SEARCHES", 3)
    spans = [_root(i, T0 + timedelta(milliseconds=200 * i), error=True) for i in range(250)]
    reader, _ = _reader(spans)
    with pytest.raises(BackendUnavailable, match="more than 3 requests"):
        await reader.find_spans(WINDOW, service="frontend", errors_only=False, limit=10)


async def test_a_trace_the_snapshot_would_not_keep_is_unknown() -> None:
    dropped = next(i for i in range(100) if not keep_trace(_trace_id(i), has_error=False))
    kept = next(i for i in range(100) if keep_trace(_trace_id(i), has_error=False))
    reader, _ = _reader([_root(dropped, T0), _root(kept, T0), _root(1000, T0, error=True)])
    assert await reader.get_trace(_trace_id(dropped)) == []
    assert [s.trace_id for s in await reader.get_trace(_trace_id(kept))] == [_trace_id(kept)]
    assert await reader.get_trace(_trace_id(1000))


async def test_topology_reads_exactly_the_window() -> None:
    reader, demo = _reader([])
    window = TimeWindow(start=T0, end=T0 + timedelta(minutes=20, microseconds=1500))
    assert await reader.topology(window) == []
    (request,) = [r for r in demo.requests if r.url.path.endswith("/dependencies")]
    end_ms = int((window.end - datetime(1970, 1, 1, tzinfo=UTC)) / timedelta(milliseconds=1))
    assert request.url.params["endTs"] == str(end_ms)
    assert request.url.params["lookback"] == str(20 * 60 * 1000 + 1)


def test_halves_cover_the_window() -> None:
    first, second = halves(TimeWindow(start=T0, end=T0 + timedelta(microseconds=3)))
    assert (first.start, first.end, second.end) == (
        T0,
        T0 + timedelta(microseconds=1),
        T0 + timedelta(microseconds=3),
    )
    assert first.end == second.start


async def test_the_bytes_read_are_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    """Security review of slice 7, finding 2: requests and spans are not enough of a bound."""
    monkeypatch.setattr(jaeger, "MAX_SEARCH_BYTES", 2_000)
    spans = [_root(i, T0 + timedelta(milliseconds=200 * i), error=True) for i in range(50)]
    reader, _ = _reader(spans)
    with pytest.raises(BackendUnavailable, match="more than 2000 bytes"):
        await reader.find_spans(WINDOW, service="frontend", errors_only=False, limit=10)


@pytest.mark.parametrize(
    "data",
    [
        [{"parent": "a" * 257, "child": "b", "callCount": 1}],
        [{"parent": "a", "child": "b", "callCount": 1}] * (jaeger.MAX_EDGES + 1),
    ],
)
def test_dependencies_are_bounded(data: list[dict[str, object]]) -> None:
    with pytest.raises(BackendUnavailable):
        jaeger.parse_dependencies({"data": data})  # type: ignore[dict-item]
