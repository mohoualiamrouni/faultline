"""Deterministic OK-trace selection and the canonical result types."""

import hashlib
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from pydantic import ValidationError

from faultline.telemetry.sampling import keep_trace, select_traces
from faultline.telemetry.types import (
    ChangeEvent,
    Series,
    SeriesPoint,
    SpanRecord,
    severity_at_least,
    severity_from_number,
)

T = datetime(2026, 9, 27, 12, tzinfo=UTC)


def trace_id(index: int) -> str:
    return hashlib.sha256(str(index).encode()).hexdigest()[:32]


def span(trace: str, status: str, index: int = 0) -> SpanRecord:
    return SpanRecord(
        trace_id=trace,
        span_id=f"{index:016x}",
        parent_span_id=None,
        service="checkout",
        operation="PlaceOrder",
        start_ts=T,
        duration_ms=1.0,
        status_code=status,  # type: ignore[arg-type]
        attrs={},
    )


def test_error_traces_are_always_kept() -> None:
    assert all(keep_trace(trace_id(i), has_error=True) for i in range(200))


def test_ok_trace_share_is_about_ten_percent_and_depends_on_the_id_only() -> None:
    kept = sum(keep_trace(trace_id(i), has_error=False) for i in range(10_000))
    assert 900 <= kept <= 1100
    assert [keep_trace(trace_id(i), False) for i in range(50)] == [
        keep_trace(trace_id(i), False) for i in range(50)
    ]


def test_a_trace_with_one_error_span_is_kept_whole() -> None:
    dropped = next(t for t in map(trace_id, range(100)) if not keep_trace(t, False))
    spans = [span(dropped, "ok", 0), span(dropped, "error", 1)]
    assert select_traces(spans) == spans
    assert select_traces([span(dropped, "ok", 0)]) == []


def test_change_interval_must_be_ordered() -> None:
    fields: dict[str, Any] = {"id": "c1", "kind": "flag", "target": "paymentFailure",
                              "service": None, "description": "x", "author": None}  # fmt: skip
    ChangeEvent(**fields, ts_earliest=T, ts_latest=T, observed_at=T)
    with pytest.raises(ValidationError, match="ts_earliest <= ts_latest <= observed_at"):
        ChangeEvent(**fields, ts_earliest=T, ts_latest=T + timedelta(seconds=1), observed_at=T)
    with pytest.raises(ValidationError):
        ChangeEvent(**fields, ts_earliest=T, ts_latest=T, observed_at=T.replace(tzinfo=None))


def test_series_points_must_increase() -> None:
    point = SeriesPoint(ts=T, value=1.0)
    with pytest.raises(ValidationError, match="increasing"):
        Series(metric="rps", service="cart", points=(point, point))
    with pytest.raises(ValidationError):
        SeriesPoint(ts=T, value=float("nan"))


@pytest.mark.parametrize(
    ("number", "level"),
    [(0, "info"), (1, "trace"), (5, "debug"), (9, "info"), (13, "warn"), (17, "error"),
     (21, "fatal"), (24, "fatal")],
)  # fmt: skip
def test_otel_severity_numbers(number: int, level: str) -> None:
    assert severity_from_number(number) == level


def test_severity_order() -> None:
    assert severity_at_least("error", "warn")
    assert not severity_at_least("info", "warn")
