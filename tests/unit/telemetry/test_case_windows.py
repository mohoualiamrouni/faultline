"""Snapshot windows (M1 plan, condition 1): 2 h of history, a fault-free control window."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from pydantic import ValidationError

from faultline.domain.base import TimeWindow
from faultline.telemetry.snapshot.format import MIN_HISTORY, SnapshotCase, SnapshotWindows

T0 = datetime(2026, 9, 27, 12, tzinfo=UTC)
END = T0 + timedelta(minutes=10)
MIN = timedelta(minutes=1)


def window(start: timedelta, end: timedelta) -> TimeWindow:
    return TimeWindow(start=T0 + start, end=T0 + end)


def case(**overrides: Any) -> SnapshotCase:
    fields: dict[str, Any] = {
        "case_id": "case-1",
        "demo_version": "3.1.0",
        "t0": T0,
        "windows": SnapshotWindows.around(T0, END),
    }
    return SnapshotCase.model_validate(fields | overrides)


def windows(**overrides: TimeWindow) -> SnapshotWindows:
    return SnapshotWindows.around(T0, END).model_copy(update=overrides)


def test_default_windows() -> None:
    built = case()
    assert built.windows.history.start == T0 - MIN_HISTORY
    assert built.windows.control == window(-32 * MIN, -12 * MIN)
    assert built.windows.incident == window(-2 * MIN, 10 * MIN)
    assert built.windows.event_window == window(-32 * MIN, 10 * MIN)


def test_history_shorter_than_two_hours_refused() -> None:
    with pytest.raises(ValidationError, match="2 h before T0"):
        case(windows=windows(history=window(-119 * MIN, 10 * MIN)))


def test_overlapping_control_and_incident_refused() -> None:
    with pytest.raises(ValidationError, match="end before the incident"):
        case(windows=windows(control=window(-10 * MIN, -1 * MIN)))


def test_control_after_a_decoy_refused() -> None:
    with pytest.raises(ValidationError, match="before the injection and every decoy"):
        case(decoy_times=(T0 - 15 * MIN,))
    assert case(decoy_times=(T0 - 8 * MIN, T0 + 5 * MIN)).decoy_times


def test_incident_must_contain_t0() -> None:
    with pytest.raises(ValidationError, match="contain T0"):
        case(windows=windows(incident=window(1 * MIN, 10 * MIN)))


def test_control_and_the_incident_start_must_lie_in_history() -> None:
    with pytest.raises(ValidationError, match="control window must lie inside the history"):
        case(windows=windows(control=window(-200 * MIN, -12 * MIN)))
    with pytest.raises(ValidationError, match="incident's start and T0 must lie inside"):
        case(windows=windows(incident=window(-200 * MIN, 10 * MIN)))


def test_the_incident_may_outlast_the_recorded_history() -> None:
    """The data ends 5 minutes after the case's alert, while the fault is still on (ADR 0010)."""
    assert case(windows=windows(incident=window(-2 * MIN, 20 * MIN))).windows.incident.end > (
        T0 + 10 * MIN
    )


def test_naive_bounds_refused_and_offsets_normalized() -> None:
    with pytest.raises(ValidationError):
        case(t0=T0.replace(tzinfo=None))
    shifted = case(t0="2026-09-27T14:00:00+02:00")
    assert shifted.t0 == T0


@pytest.mark.parametrize("case_id", ["../x", "Case", "-x", "a/b"])
def test_case_id_is_a_safe_id(case_id: str) -> None:
    with pytest.raises(ValidationError):
        case(case_id=case_id)
