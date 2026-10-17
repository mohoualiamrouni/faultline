"""The rule that derives an investigation's windows from its alert (ADR 0010)."""

from datetime import UTC, datetime, timedelta

from hypothesis import given
from hypothesis import strategies as st

from faultline.domain.contracts import Alert, Severity
from faultline.telemetry.reference import (
    WATCHDOG_ALERTS,
    anchor,
    data_windows,
    event_range,
    investigable,
    investigation_range,
    reference_window,
    replay_clock,
)

STARTS = st.datetimes(
    min_value=datetime(2020, 1, 1),  # noqa: DTZ001
    max_value=datetime(2040, 1, 1),  # noqa: DTZ001
    timezones=st.just(UTC),
)


def alert(name: str, starts_at: datetime, fingerprint: str = "0123456789abcdef") -> Alert:
    return Alert(
        fingerprint=fingerprint, name=name, severity=Severity.SEV3, service="payment", labels={},
        annotations={}, starts_at=starts_at, source="alertmanager",
    )  # fmt: skip


@given(STARTS)
def test_the_reference_window_is_the_20_minutes_ending_12_minutes_before_the_alert(
    start: datetime,
) -> None:
    window = reference_window(start)
    assert window.end == anchor(start) - timedelta(minutes=12)
    assert window.end - window.start == timedelta(minutes=20)


@given(STARTS, st.timedeltas(min_value=timedelta(0), max_value=timedelta(hours=3)))
def test_the_range_runs_from_2_hours_before_the_alert_to_now(
    start: datetime, after: timedelta
) -> None:
    now = start + after
    assert investigation_range(start, now).start == anchor(start) - timedelta(hours=2)
    assert investigation_range(start, now).end == now


def test_the_anchor_is_the_alert_start_floored_to_the_15_s_grid() -> None:
    start = datetime(2026, 10, 20, 10, 2, 13, 457_000, tzinfo=UTC)
    assert anchor(start) == datetime(2026, 10, 20, 10, 2, 0, tzinfo=UTC)
    assert anchor(datetime(2026, 10, 20, 10, 2, 15, tzinfo=UTC)).second == 15


@given(STARTS)
def test_the_data_ends_5_minutes_after_the_alert_and_every_extent_is_on_the_grid(
    start: datetime,
) -> None:
    metrics, events = data_windows(start)
    a = anchor(start)
    assert metrics.end == events.end == replay_clock(start) == a + timedelta(minutes=5)
    assert events.start == a - timedelta(minutes=47)
    assert metrics.start == a - timedelta(hours=2, minutes=15)
    assert reference_window(start).start >= events.start  # the graph's traces are recorded
    assert event_range(start, events.end) == events
    for moment in (metrics.start, events.start, reference_window(start).end):
        assert moment.second % 15 == 0
        assert moment.microsecond == 0


def test_the_watchdog_never_starts_an_investigation_and_order_is_by_start() -> None:
    t = datetime(2026, 10, 20, 10, 0, tzinfo=UTC)
    alerts = [
        alert("FaultlineErrorRatioHigh", t + timedelta(minutes=2), "b" * 16),
        alert(next(iter(WATCHDOG_ALERTS)), t),
        alert("FaultlineErrorRatioHigh", t + timedelta(minutes=2), "a" * 16),
        alert("FaultlineErrorRatioHigh", t + timedelta(minutes=1), "c" * 16),
    ]
    assert [a.fingerprint for a in investigable(alerts)] == ["c" * 16, "a" * 16, "b" * 16]
