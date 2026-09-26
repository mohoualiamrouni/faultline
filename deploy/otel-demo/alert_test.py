"""`make demo-alert-test`: prove that Alertmanager receives alerts, from us and from Prometheus.

1. Posts a synthetic alert, FaultlineSyntheticTest, to Alertmanager's /api/v2/alerts.
2. Reads /api/v2/alerts until it holds both that alert and FaultlineWatchdog, the always-firing rule
   the demo's Prometheus evaluates (overlays/rules/faultline.rules.yml), or the timeout passes.

Standard library only, a timeout on every request, UTC timestamps (CLAUDE.md rule 13).
"""

import json
import sys
import time
import urllib.request
from datetime import UTC, datetime, timedelta
from typing import Any

ALERTMANAGER = "http://127.0.0.1:9093"
EXPECTED = ("FaultlineSyntheticTest", "FaultlineWatchdog")
REQUEST_TIMEOUT_SECONDS = 5
WAIT_SECONDS = 150  # rule evaluation (15 s) + Prometheus send + group_wait (10 s), with margin
POLL_SECONDS = 5


def synthetic_alert(now: datetime) -> list[dict[str, Any]]:
    """The alert posted in step 1. Pure."""
    return [
        {
            "labels": {"alertname": EXPECTED[0], "severity": "none", "source": "faultline"},
            "annotations": {"summary": "Synthetic alert posted by make demo-alert-test."},
            "startsAt": now.isoformat(),
            "endsAt": (now + timedelta(minutes=5)).isoformat(),
        }
    ]


def names(alerts: list[dict[str, Any]]) -> set[str]:
    """Alert names in an /api/v2/alerts response. Pure."""
    return {alert.get("labels", {}).get("alertname", "") for alert in alerts}


def request(method: str, path: str, body: object = None) -> Any:
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(  # noqa: S310 (fixed loopback URL)
        f"{ALERTMANAGER}{path}",
        data=data,
        method=method,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT_SECONDS) as response:  # noqa: S310
        payload = response.read()
    return json.loads(payload) if payload else None


def main() -> int:
    request("POST", "/api/v2/alerts", synthetic_alert(datetime.now(UTC)))
    print(f"posted {EXPECTED[0]}")
    deadline = time.monotonic() + WAIT_SECONDS
    seen: set[str] = set()
    while time.monotonic() < deadline:
        seen = names(request("GET", "/api/v2/alerts"))
        if set(EXPECTED) <= seen:
            print(f"Alertmanager holds {', '.join(EXPECTED)}")
            return 0
        time.sleep(POLL_SECONDS)
    print(f"timed out after {WAIT_SECONDS}s; Alertmanager holds {sorted(seen)}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
