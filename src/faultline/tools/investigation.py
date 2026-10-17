"""The context of an investigation's tool calls, from its alert alone (ADR 0010).

The investigation's range and the reference window the topology tools read come from the alert's
start by the rule in `telemetry.reference`, the same live and on replay. On replay, "now" is the
end of the recorded data (`meta.json` extents): the snapshot's world stops there. Nothing here
reads a case: `case.yaml` stays on the evaluation side.
"""

import json
from collections.abc import Sequence
from datetime import datetime

from faultline.domain.contracts import Alert
from faultline.domain.errors import ConfigError
from faultline.llm.budgets import BudgetTracker
from faultline.telemetry.backend import TelemetryBackend
from faultline.telemetry.reference import investigable, investigation_range, reference_window
from faultline.telemetry.snapshot.store import SnapshotData
from faultline.tools.evidence import EvidenceSink
from faultline.tools.registry import DEFAULT_TIMEOUT_SECONDS, ToolContext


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
    callers build one per call, so the clock moves)."""
    return ToolContext(
        investigation_id=investigation_id,
        agent=agent,
        backend=backend,
        sink=sink,
        bounds=investigation_range(alert_start, now),
        topology_window=reference_window(alert_start),
        budget=budget,
        clock=lambda: now,
        timeout_seconds=timeout_seconds,
    )


def replay_now(data: SnapshotData) -> datetime:
    """The end of the recorded data: "now" for an investigation of a snapshot."""
    return data.meta.extents.metrics.end


def choose_alert(alerts: Sequence[Alert], fingerprint: str | None) -> Alert:
    """The alert to investigate: the one named by its fingerprint, or else the only alert that
    can start an investigation. Refused when that is ambiguous."""
    candidates = investigable(alerts)
    if fingerprint is not None:
        named = [alert for alert in candidates if alert.fingerprint == fingerprint]
        if not named:
            raise ConfigError("no alert that can start an investigation has this fingerprint")
        return named[0]
    if len(candidates) != 1:
        listed = "; ".join(
            f"{alert.fingerprint} {json.dumps(alert.name)} from {alert.starts_at.isoformat()}"
            for alert in candidates
        )
        raise ConfigError(
            f"{len(candidates)} alerts can start an investigation; name one with --alert"
            + (f": {listed}" if listed else "")
        )
    return candidates[0]
