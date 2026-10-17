"""The context of an investigation's tool calls, from its alert alone (ADR 0010).

The investigation's range, the events' range and the reference window the topology tools read
come from the alert's start by the rule in `telemetry.reference`, the same live and on replay. On
replay, "now" is the end of the recorded data, 5 minutes after the alert (`meta.json` extents):
the snapshot's world stops there. Nothing here reads a case: `case.yaml` stays on the evaluation
side.
"""

import json
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Final

from faultline.domain.contracts import Alert
from faultline.domain.errors import ConfigError
from faultline.llm.budgets import BudgetTracker
from faultline.telemetry.backend import TelemetryBackend
from faultline.telemetry.reference import (
    event_range,
    investigable,
    investigation_range,
    reference_window,
)
from faultline.telemetry.snapshot.store import SnapshotData, alert_extents
from faultline.tools import digests as fmt
from faultline.tools.evidence import EvidenceSink
from faultline.tools.registry import DEFAULT_TIMEOUT_SECONDS, ToolContext

MAX_ALERT_AGE: Final = timedelta(hours=24)
CLOCK_SKEW: Final = timedelta(seconds=60)
MAX_LISTED: Final = 5


def alert_context(
    alert_start: datetime,
    now: datetime,
    *,
    investigation_id: str,
    agent: str,
    backend: TelemetryBackend,
    sink: EvidenceSink,
    budget: BudgetTracker | None = None,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> ToolContext:
    """The context of one call: windows from the alert's start, the clock fixed at `now` (live
    callers build one per call, so the clock moves). Trace and log windows are cut to the
    events' range."""
    return ToolContext(
        investigation_id=investigation_id,
        agent=agent,
        backend=backend,
        sink=sink,
        bounds=investigation_range(alert_start, now),
        topology_window=reference_window(alert_start),
        event_bounds=event_range(alert_start, now),
        budget=budget,
        clock=lambda: now,
        timeout_seconds=timeout_seconds,
    )


def replay_now(data: SnapshotData) -> datetime:
    """The end of the recorded data, 5 minutes after the snapshot's alert: "now" for an
    investigation of a snapshot."""
    return data.meta.extents.events.end


def replay_alerts(data: SnapshotData) -> list[Alert]:
    """The alerts a replay can start from: those whose windows the snapshot's data follows,
    usually the snapshot's alert alone. Another alert would get refusals whose pattern points at
    the snapshot's alert, the first one after T0 (security review, 2026-10-17)."""
    return [
        alert
        for alert in investigable(data.alerts)
        if alert_extents(alert.starts_at) == data.meta.extents
    ]


def choose_alert(alerts: Sequence[Alert], fingerprint: str | None, now: datetime) -> Alert:
    """The alert to investigate: the one named by its fingerprint, or else the only alert that
    can start an investigation. Refused when that is ambiguous, or when the alert did not start
    within `MAX_ALERT_AGE` before `now` (a crafted start would give a range of decades). Text
    from telemetry is cleaned and quoted, and at most `MAX_LISTED` alerts are listed (security
    review, 2026-10-17)."""
    candidates = investigable(alerts)
    if fingerprint is not None:
        named = [alert for alert in candidates if alert.fingerprint == fingerprint]
        if not named:
            raise ConfigError("no alert that can start an investigation has this fingerprint")
        if len(named) > 1:  # one label set that fired twice (security review, 2026-10-17)
            starts = ", ".join(alert.starts_at.isoformat() for alert in named[:MAX_LISTED])
            raise ConfigError(f"{len(named)} alerts have this fingerprint, from {starts}")
        chosen = named[0]
    elif len(candidates) == 1:
        chosen = candidates[0]
    else:
        listed = "; ".join(
            f"{json.dumps(alert.fingerprint[:64])} {fmt.quoted(fmt.clean(alert.name))} from"
            f" {alert.starts_at.isoformat()}"
            for alert in candidates[:MAX_LISTED]
        )
        more = f" and {len(candidates) - MAX_LISTED} more" if len(candidates) > MAX_LISTED else ""
        raise ConfigError(
            f"{len(candidates)} alerts can start an investigation; name one with --alert"
            + (f": {listed}{more}" if listed else "")
        )
    if not now - MAX_ALERT_AGE <= chosen.starts_at <= now + CLOCK_SKEW:
        raise ConfigError("the alert did not start within the 24 hours before now")
    return chosen
