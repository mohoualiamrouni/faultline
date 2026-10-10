"""Jaeger 2.19.0 client: the demo's base path, raw traces, empty windows, malformed spans."""

from datetime import UTC, datetime, timedelta
from typing import Any

import httpx2
import pytest
from pydantic import JsonValue

from faultline.config.settings import Settings
from faultline.domain.base import TimeWindow
from faultline.domain.errors import BackendUnavailable
from faultline.telemetry.live.http import client
from faultline.telemetry.live.jaeger import JaegerReader, parse_spans
from faultline.telemetry.timeparse import to_unix_nanos

T0 = datetime(2026, 9, 27, 12, 0, tzinfo=UTC)
TRACE = "0af7651916cd43dd8448eb211c80319c"


def _span(span_id: str, start: datetime | None = T0, **extra: JsonValue) -> dict[str, JsonValue]:
    span: dict[str, JsonValue] = {
        "traceId": TRACE,
        "spanId": span_id,
        "name": "GetProduct",
        "endTimeUnixNano": str(to_unix_nanos(T0 + timedelta(milliseconds=5))),
        "status": {"code": 2},
        **extra,
    }
    if start is not None and "startTimeUnixNano" not in extra:
        span["startTimeUnixNano"] = str(to_unix_nanos(start))
    return span


def _answer(*spans: JsonValue) -> Any:
    resource = {
        "attributes": [{"key": "service.name", "value": {"stringValue": "product-catalog"}}]
    }
    return {
        "result": {
            "resourceSpans": [{"resource": resource, "scopeSpans": [{"spans": list(spans)}]}]
        }
    }


def _reader(
    answer: JsonValue, base_url: str = "http://localhost:16686/jaeger/ui"
) -> tuple[JaegerReader, list[httpx2.Request]]:
    seen: list[httpx2.Request] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        if request.url.path.endswith("/services"):
            return httpx2.Response(200, json={"services": ["product-catalog"]})
        if request.url.path.endswith("/dependencies"):
            return httpx2.Response(200, json={"data": [], "total": 0, "errors": None})
        return httpx2.Response(200, json=answer)

    http = client(base_url, transport=httpx2.MockTransport(handle))
    return JaegerReader(http, clock=lambda: T0), seen


def test_default_url_carries_the_demo_base_path() -> None:
    assert str(Settings(_env_file=None).jaeger_url).rstrip("/").endswith(":16686/jaeger/ui")


async def test_every_call_goes_under_the_base_path() -> None:
    reader, seen = _reader(_answer(_span("00f067aa0ba902b7")))
    window = TimeWindow(start=T0, end=T0 + timedelta(minutes=5))
    await reader.find_spans(window, service=None, errors_only=False, limit=10)
    await reader.get_trace(TRACE)
    await reader.topology()
    assert len(seen) == 4
    assert all(r.url.path.startswith("/jaeger/ui/api/") for r in seen)
    assert [r.url.path for r in seen][:2] == [
        "/jaeger/ui/api/v3/services",
        "/jaeger/ui/api/v3/traces",
    ]


async def test_raw_traces_are_requested() -> None:
    reader, seen = _reader(_answer(_span("00f067aa0ba902b7")))
    window = TimeWindow(start=T0, end=T0 + timedelta(minutes=5))
    await reader.find_spans(window, service="product-catalog", errors_only=False, limit=10)
    await reader.get_trace(TRACE)
    assert seen[0].url.params["query.rawTraces"] == "true"
    assert seen[1].url.params["rawTraces"] == "true"


async def test_empty_window_returns_nothing_without_a_call() -> None:
    """Jaeger answers 400 to `startTimeMin == startTimeMax`; replay has no span there either."""
    reader, seen = _reader(_answer())
    spans = await reader.find_spans(
        TimeWindow(start=T0, end=T0), service=None, errors_only=False, limit=10
    )
    assert spans == []
    assert seen == []


def test_span_without_start_is_skipped() -> None:
    """pdata omits a zero `startTimeUnixNano`; such a span must not raise a KeyError."""
    spans = parse_spans(_answer(_span("00f067aa0ba902b7", start=None), _span("00f067aa0ba902b8")))
    assert [s.span_id for s in spans] == ["00f067aa0ba902b8"]


@pytest.mark.parametrize("span_id", ["AA8GqguqArc=", "00f067aa0ba902", "zzf067aa0ba902b7", 7])
def test_ids_must_be_hex(span_id: JsonValue) -> None:
    """OTLP JSON and pdata write hex ids; base64 or anything else is malformed."""
    with pytest.raises(BackendUnavailable):
        parse_spans(_answer(_span("x", spanId=span_id)))


def test_hex_ids_are_lowercased() -> None:
    (span,) = parse_spans(_answer(_span("00F067AA0BA902B7")))
    assert span.span_id == "00f067aa0ba902b7"
    assert span.status_code == "error"


def test_malformed_span_reports_no_content() -> None:
    with pytest.raises(BackendUnavailable) as raised:
        parse_spans(_answer(_span("00f067aa0ba902b7", startTimeUnixNano="secret=hunter2")))
    assert "hunter2" not in str(raised.value)
