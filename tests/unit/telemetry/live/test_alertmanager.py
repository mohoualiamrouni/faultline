"""Alerts from Alertmanager's API v2 (`gettableAlerts`, v0.34.1 OpenAPI)."""

import hashlib
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx2
import pytest

from faultline.domain.base import TimeWindow
from faultline.domain.contracts import Severity
from faultline.domain.errors import BackendUnavailable
from faultline.telemetry.live.alertmanager import AlertmanagerReader, parse_alerts
from faultline.telemetry.live.http import client

T0 = datetime(2026, 10, 11, 12, 0, tzinfo=UTC)


def _alert(name: str, starts: str, **labels: str) -> dict[str, Any]:
    return {
        "labels": {"alertname": name, **labels},
        "annotations": {"summary": f"{name} fired"},
        "fingerprint": hashlib.sha256(name.encode()).hexdigest()[:16],
        "startsAt": starts,
        "endsAt": "2026-10-11T13:00:00.000Z",
        "updatedAt": starts,
        "receivers": [{"name": "null"}],
        "status": {"state": "active", "silencedBy": [], "inhibitedBy": [], "mutedBy": []},
    }


def test_alerts_are_mapped() -> None:
    (alert,) = parse_alerts(
        [
            _alert(
                "CheckoutErrors",
                "2026-10-11T14:05:00.123+02:00",
                severity="critical",
                service_name="checkout",
            )
        ]
    )
    assert alert.name == "CheckoutErrors"
    assert alert.severity is Severity.SEV1
    assert alert.service == "checkout"
    assert alert.starts_at == datetime(2026, 10, 11, 12, 5, 0, 123000, tzinfo=UTC)
    assert alert.source == "alertmanager"


@pytest.mark.parametrize(
    ("label", "severity"),
    [("critical", Severity.SEV1), ("error", Severity.SEV2), ("major", Severity.SEV2),
     ("warning", Severity.SEV3), ("none", Severity.SEV4), ("", Severity.SEV4)],
)  # fmt: skip
def test_severity_labels(label: str, severity: Severity) -> None:
    (alert,) = parse_alerts([_alert("A", "2026-10-11T12:00:00Z", severity=label)])
    assert alert.severity is severity


@pytest.mark.parametrize(
    "body",
    [
        {"alerts": []},
        [{"labels": {}}],
        [_alert("A", "2026-10-11T12:00:00")],
        ["x"],
        [_alert("A", "2026-10-11T12:00:00Z") | {"fingerprint": ""}],
        [_alert("A", "2026-10-11T12:00:00Z") | {"fingerprint": "jane.doe@example.com"}],
        [_alert("A", "2026-10-11T12:00:00Z") | {"fingerprint": 1234}],
    ],
)
def test_a_malformed_answer_is_refused_without_its_content(body: Any) -> None:
    with pytest.raises(BackendUnavailable) as raised:
        parse_alerts(body)
    assert "2026" not in str(raised.value)
    assert "jane" not in str(raised.value)


async def test_only_alerts_that_started_in_the_window_in_order() -> None:
    answer = [
        _alert("Late", "2026-10-11T12:30:00Z"),
        _alert("Watchdog", "2026-10-10T08:00:00Z"),
        _alert("B", "2026-10-11T12:05:00Z"),
        _alert("A", "2026-10-11T12:05:00Z"),
    ]

    def handle(request: httpx2.Request) -> httpx2.Response:
        assert request.url.path == "/api/v2/alerts"
        return httpx2.Response(200, json=answer)

    reader = AlertmanagerReader(client("http://am.test", transport=httpx2.MockTransport(handle)))
    found = await reader.alerts(TimeWindow(start=T0, end=T0 + timedelta(minutes=30)))
    assert [alert.name for alert in found] == ["A", "B"]
