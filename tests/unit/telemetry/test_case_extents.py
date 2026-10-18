"""Which cases the recorder keeps, from their alert (ADR 0010, `store.case_extents`).

A refused case counts as not recorded: the rule decides which faults reach the dataset, so it is
tested as a whole (evaluation review, 2026-10-17).
"""

from datetime import UTC, datetime, timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from faultline.domain.base import TimeWindow
from faultline.domain.contracts import Alert, Severity
from faultline.domain.errors import CaseRefused, SnapshotError
from faultline.telemetry.reference import data_windows
from faultline.telemetry.snapshot.format import SnapshotCase, SnapshotWindows, TriggerAlert
from faultline.telemetry.snapshot.store import alert_extents, case_extents

T0 = datetime(2026, 10, 20, 12, 0, tzinfo=UTC)
MIN = timedelta(minutes=1)
STEP = timedelta(seconds=15)


def alert(starts_at: datetime, name: str = "FaultlineErrorRatioHigh") -> Alert:
    return Alert(
        fingerprint="0123456789abcdef", name=name, severity=Severity.SEV3, service="payment",
        labels={}, annotations={}, starts_at=starts_at, source="alertmanager",
    )  # fmt: skip


def case_for(start: datetime, incident_end: datetime) -> SnapshotCase:
    """The recorder's case: default windows, the history the alert's series cover."""
    return SnapshotCase(
        case_id="c1",
        demo_version="3.1.0",
        t0=T0,
        windows=SnapshotWindows(
            history=data_windows(start)[0],
            control=TimeWindow(start=T0 - 32 * MIN, end=T0 - 12 * MIN),
            incident=TimeWindow(start=T0 - 2 * MIN, end=incident_end),
        ),
        trigger_alert=TriggerAlert(fingerprint="0123456789abcdef", starts_at=start),
    )


def kept(start: datetime, incident_end: datetime) -> bool:
    try:
        case_extents(case_for(start, incident_end), [alert(start)])
    except (SnapshotError, ValidationError):
        return False
    return True


def test_a_kept_case_gets_its_alert_extents() -> None:
    start = T0 + 2 * MIN
    assert case_extents(case_for(start, T0 + 10 * MIN), [alert(start)]) == alert_extents(start)


@pytest.mark.parametrize(
    ("after_t0", "incident_minutes", "is_kept"),
    [
        (timedelta(0), 10, True),  # an alert at T0
        (-STEP, 10, False),  # before T0
        (5 * MIN - STEP, 10, True),  # the data ends 15 s before the fault does
        (5 * MIN, 10, False),  # the data would end with the fault: refused
        (12 * MIN, 30, True),  # its reference window ends at T0
        (12 * MIN + STEP, 30, False),  # its reference window reaches the injection
        (16 * MIN, 30, False),  # not even a valid case: under 2 h of history before T0
    ],
)
def test_the_limits_of_the_rule(after_t0: timedelta, incident_minutes: int, is_kept: bool) -> None:
    assert kept(T0 + after_t0, T0 + incident_minutes * MIN) is is_kept


@pytest.mark.parametrize(
    ("after_t0", "incident_minutes", "reason"),
    [
        (-STEP, 10, "alert_before_t0"),
        (5 * MIN, 10, "fault_off_within_5_min"),
        (12 * MIN + STEP, 30, "alert_after_12_min"),
    ],
)
def test_each_refusal_names_its_reason_and_the_alert_start(
    after_t0: timedelta, incident_minutes: int, reason: str
) -> None:
    """The refusal journal counts refusals by these codes (owner, 2026-10-18)."""
    start = T0 + after_t0
    with pytest.raises(CaseRefused) as refused:
        case_extents(case_for(start, T0 + incident_minutes * MIN), [alert(start)])
    assert (refused.value.reason, refused.value.alert_start) == (reason, start)


def test_the_named_alert_must_be_an_incident_alert_the_snapshot_holds() -> None:
    start = T0 + 2 * MIN
    case = case_for(start, T0 + 10 * MIN)
    with pytest.raises(SnapshotError, match="not one of its incident alerts"):
        case_extents(case, [alert(start, "FaultlineWatchdog")])
    with pytest.raises(SnapshotError, match="not one of its incident alerts"):
        case_extents(case, [alert(start + STEP)])
    with pytest.raises(SnapshotError, match="names no alert"):
        case_extents(case.model_copy(update={"trigger_alert": None}), [alert(start)])


def test_a_history_other_than_the_alert_series_is_refused() -> None:
    start = T0 + 2 * MIN
    case = case_for(start, T0 + 10 * MIN)
    windows = case.windows.model_copy(update={"history": data_windows(start + STEP)[0]})
    with pytest.raises(SnapshotError, match="history is not the alert's series"):
        case_extents(case.model_copy(update={"windows": windows}), [alert(start)])


@given(
    st.integers(min_value=-8, max_value=80).map(lambda steps: steps * STEP),
    st.integers(min_value=1, max_value=160).map(lambda steps: steps * STEP),
)
def test_a_case_is_kept_exactly_when_its_alert_came_in_time(
    after_t0: timedelta, incident: timedelta
) -> None:
    """Kept if and only if the alert started from T0 to 12 minutes after it, and the fault
    stayed on more than 5 minutes after the alert. The 15 minutes of margin never bind."""
    start = T0 + after_t0
    expected = timedelta(0) <= after_t0 <= 12 * MIN and start + 5 * MIN < T0 + incident
    assert kept(start, T0 + incident) is expected
