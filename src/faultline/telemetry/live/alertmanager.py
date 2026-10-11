"""Alerts from Alertmanager's API v2 (v0.34.1, checked against `api/v2/openapi.yaml` at the tag on
2026-10-11), for a snapshot's `alerts.json` (M1 slice 7).

`GET /api/v2/alerts` returns `gettableAlerts`: each has `labels`, `annotations`, `fingerprint`,
`startsAt`, `endsAt`, `updatedAt`, `receivers` and `status`. The default filters (`active`,
`silenced`, `inhibited`, `unprocessed` all true) are kept, so every alert Alertmanager still holds
is listed. Alertmanager keeps alerts in memory and drops resolved ones after a while, so this
reads what it still holds when the snapshot is recorded; M2 replaces it with the webhook capture.

Mapping to `Alert`: `name` is the `alertname` label; `service` is the `service` label, else
`service_name`; the `severity` label maps `critical` to SEV1, `error` and `major` to SEV2,
`warning` to SEV3 and anything else (the demo's watchdog says `none`) to SEV4.
"""

import re
from typing import Final

import httpx2
from pydantic import JsonValue, ValidationError

from faultline.domain.base import TimeWindow
from faultline.domain.contracts import Alert, Severity
from faultline.domain.errors import BackendUnavailable, TimestampError
from faultline.telemetry.live.http import expect_ok, request_json
from faultline.telemetry.timeparse import from_iso8601

BACKEND: Final = "alertmanager"
MAX_ALERTS: Final = 1000
# Alertmanager writes a fingerprint as 16 hexadecimal characters (`model.Fingerprint.String`);
# anything else is refused, since it would be stored as is (security review of slice 7).
_FINGERPRINT: Final = re.compile(r"[0-9a-f]{16}")
_SEVERITY: Final = {
    "critical": Severity.SEV1,
    "error": Severity.SEV2,
    "major": Severity.SEV2,
    "warning": Severity.SEV3,
}


def _labels(value: JsonValue) -> dict[str, str]:
    if not isinstance(value, dict):
        raise ValueError("malformed label set")
    return {str(key): str(item) for key, item in value.items()}


def parse_alerts(body: JsonValue) -> list[Alert]:
    """The alerts of a `GET /api/v2/alerts` answer. Pure; a malformed alert raises
    `BackendUnavailable` with a fixed message."""
    if not isinstance(body, list) or len(body) > MAX_ALERTS:
        raise BackendUnavailable(f"{BACKEND} answer is not a list of at most {MAX_ALERTS} alerts")
    alerts: list[Alert] = []
    try:
        for raw in body:
            if not isinstance(raw, dict):
                raise ValueError("malformed alert")
            labels = _labels(raw.get("labels"))
            starts_at, fingerprint = raw["startsAt"], raw["fingerprint"]
            if not isinstance(starts_at, str):
                raise ValueError("malformed startsAt")
            if not isinstance(fingerprint, str) or not _FINGERPRINT.fullmatch(fingerprint):
                raise ValueError("malformed fingerprint")
            alerts.append(
                Alert(
                    fingerprint=fingerprint,
                    name=labels.get("alertname") or "unnamed",
                    severity=_SEVERITY.get(labels.get("severity", ""), Severity.SEV4),
                    service=labels.get("service") or labels.get("service_name"),
                    labels=labels,
                    annotations=_labels(raw.get("annotations", {})),
                    starts_at=from_iso8601(starts_at),
                    source="alertmanager",
                )
            )
    except (KeyError, TypeError, ValueError, TimestampError, ValidationError) as error:
        raise BackendUnavailable(f"{BACKEND} answer has a malformed alert") from error
    return alerts


class AlertmanagerReader:
    def __init__(self, http: httpx2.AsyncClient) -> None:
        self._http = http

    async def alerts(self, window: TimeWindow) -> list[Alert]:
        """Alerts that started in the half-open window, ordered by (start, fingerprint)."""
        response = await request_json(self._http, BACKEND, "GET", "/api/v2/alerts")
        found = [
            alert
            for alert in parse_alerts(expect_ok(response, BACKEND))
            if window.start <= alert.starts_at < window.end
        ]
        return sorted(found, key=lambda alert: (alert.starts_at, alert.fingerprint))
