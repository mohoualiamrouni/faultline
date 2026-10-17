"""The investigation's windows, derived from the alert that starts it (ADR 0010).

Everything an investigating agent sees during an evaluation must also exist in production, and
the case file (`case.yaml`: T0, the fault-free control window, the scenario, the label) does not.
So the windows of an investigation come from its alert alone, by one fixed rule, the same live
and on replay (owner's decision of 2026-10-17):
- the anchor is the alert's start, truncated to the second;
- the reference window, the baseline the topology tools read, is the 20 minutes ending
  12 minutes before the anchor: a fault that the alert detected within 12 minutes is not in it;
- the investigation's range is the 2 hours before the anchor up to now (the clock).

The recorder (`snapshot record`) applies the same rule to the alert that started first after
the injection, so a snapshot holds the service graph of that alert's reference window
(`meta.json` extents). The watchdog alert, always firing, never starts an investigation.

Pure functions only.
"""

from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Final

from faultline.domain.base import TimeWindow
from faultline.domain.contracts import Alert

REFERENCE_END_BEFORE_ALERT: Final = timedelta(minutes=12)
REFERENCE_LENGTH: Final = timedelta(minutes=20)
LOOKBACK: Final = timedelta(hours=2)
# Always firing (deploy/otel-demo/overlays/rules/faultline.rules.yml): it proves the alert path
# works and says nothing about an incident.
WATCHDOG_ALERTS: Final = frozenset({"FaultlineWatchdog"})


def anchor(alert_start: datetime) -> datetime:
    """The alert's start truncated to the second: Alertmanager reports milliseconds."""
    return alert_start.replace(microsecond=0)


def reference_window(alert_start: datetime) -> TimeWindow:
    """The 20 minutes ending 12 minutes before the alert started."""
    end = anchor(alert_start) - REFERENCE_END_BEFORE_ALERT
    return TimeWindow(start=end - REFERENCE_LENGTH, end=end)


def investigation_range(alert_start: datetime, now: datetime) -> TimeWindow:
    """From 2 hours before the alert started up to `now`; every call window is cut to it."""
    return TimeWindow(start=anchor(alert_start) - LOOKBACK, end=now)


def investigable(alerts: Iterable[Alert]) -> list[Alert]:
    """The alerts that can start an investigation, in start order (the watchdog cannot)."""
    found = [alert for alert in alerts if alert.name not in WATCHDOG_ALERTS]
    return sorted(found, key=lambda alert: (alert.starts_at, alert.fingerprint))
