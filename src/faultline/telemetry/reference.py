"""The investigation's windows, derived from the alert that starts it (ADR 0010).

Everything an investigating agent sees during an evaluation must also exist in production, and
the case file (`case.yaml`: T0, the fault-free control window, the scenario, the label) does not.
So the windows of an investigation come from its alert alone, by one fixed rule, the same live
and on replay (owner's decision of 2026-10-17):
- the anchor A is the alert's start, floored to the 15 s grid of the metric catalog, so every
  window below lies on the grid;
- the reference window, the baseline the topology tools read, is the 20 minutes ending
  12 minutes before A: a fault that the alert detected within 12 minutes is not in it;
- the investigation's range is the 2 hours before A up to now (the clock); trace and log
  windows are cut to the events' range, from 47 minutes before A, so live and replay read the
  same range and replay never has to refuse one.

A snapshot's data is cut by the same anchor, never by the case (security and evaluation
reviews, 2026-10-17: extents derived from T0 showed T0 in refusal messages, and the replay clock
was T0 + 10 min):
- catalog series cover A - 2 h 15 min to A + 5 min;
- traces, logs, alerts and changes end at A + 5 min; traces, logs and alerts start at A - 47 min;
- the service graph covers the reference window;
- on replay, now is A + 5 min, while the fault is still on: the recorder refuses a case whose
  alert started less than 5 minutes before the end of its incident, so the data never shows the
  recovery or the change that undid the fault.
The 15 minutes of margin let the case's own windows fit when its alert started at most
15 minutes after T0: the 2 h of history before T0 (M1 plan, condition 1) and the fault-free
control window from T0 - 32 min. The recorder checks they do (`store.case_extents`).

The recorder takes as a case's alert only one of Faultline's incident rules (`INCIDENT_ALERTS`),
never the watchdog, which always fires.

Pure functions only.
"""

from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Final

from faultline.domain.base import TimeWindow
from faultline.domain.contracts import Alert
from faultline.telemetry.metric_catalog import STEP
from faultline.telemetry.timeparse import EPOCH

REFERENCE_END_BEFORE_ALERT: Final = timedelta(minutes=12)
REFERENCE_LENGTH: Final = timedelta(minutes=20)
LOOKBACK: Final = timedelta(hours=2)
HORIZON: Final = timedelta(minutes=5)  # on replay, now is A + 5 min
MARGIN: Final = timedelta(minutes=15)  # how late after T0 a case's alert may start
EVENTS_LEAD: Final = REFERENCE_END_BEFORE_ALERT + REFERENCE_LENGTH + MARGIN  # 47 min
METRICS_LEAD: Final = LOOKBACK + MARGIN  # 2 h 15 min
# deploy/otel-demo/overlays/rules/faultline.rules.yml. The watchdog always fires: it proves the
# alert path works and says nothing about an incident.
WATCHDOG_ALERTS: Final = frozenset({"FaultlineWatchdog"})
INCIDENT_ALERTS: Final = frozenset({"FaultlineErrorRatioHigh"})


def anchor(alert_start: datetime) -> datetime:
    """The alert's start floored to the 15 s grid (counted from the epoch, as the catalog)."""
    return EPOCH + ((alert_start - EPOCH) // STEP) * STEP


def reference_window(alert_start: datetime) -> TimeWindow:
    """The 20 minutes ending 12 minutes before the alert started."""
    end = anchor(alert_start) - REFERENCE_END_BEFORE_ALERT
    return TimeWindow(start=end - REFERENCE_LENGTH, end=end)


def investigation_range(alert_start: datetime, now: datetime) -> TimeWindow:
    """From 2 hours before the alert started up to `now`; every call window is cut to it."""
    return TimeWindow(start=anchor(alert_start) - LOOKBACK, end=now)


def event_range(alert_start: datetime, now: datetime) -> TimeWindow:
    """From 47 minutes before the alert started up to `now`: trace and log windows are cut to
    it."""
    return TimeWindow(start=anchor(alert_start) - EVENTS_LEAD, end=now)


def data_windows(alert_start: datetime) -> tuple[TimeWindow, TimeWindow]:
    """What a snapshot anchored at this alert holds: catalog series, and events (traces, logs,
    alerts; changes end with them)."""
    a = anchor(alert_start)
    end = a + HORIZON
    return (
        TimeWindow(start=a - METRICS_LEAD, end=end),
        TimeWindow(start=a - EVENTS_LEAD, end=end),
    )


def replay_clock(alert_start: datetime) -> datetime:
    """Now, on the replay of a snapshot anchored at this alert."""
    return anchor(alert_start) + HORIZON


def investigable(alerts: Iterable[Alert]) -> list[Alert]:
    """The alerts that can start an investigation, in start order (the watchdog cannot)."""
    found = [alert for alert in alerts if alert.name not in WATCHDOG_ALERTS]
    return sorted(found, key=lambda alert: (alert.starts_at, alert.fingerprint))
