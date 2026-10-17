"""A small synthetic snapshot for unit tests: payment starts failing at T0 (M1 plan, slice 2).

Deterministic: no clock, no randomness. `tests/unit/telemetry/test_snapshot_format.py` rebuilds it
and compares the hashes with the committed copy, so the fixture and this generator cannot drift.
Regenerate after a change to the format, the metric catalog or pyarrow:

    uv run python -m tests.fixtures.synthetic_snapshot

The story: five services; at T0 the `paymentFailure` flag goes to 50 percent (a change whose time
is known within 20 s), payment answers half its calls with errors, checkout's error ratio and
latency follow 30 s later, and an alert fires at T0 + 2 min. A decoy configuration change lands
8 minutes before T0, after the control window ends.
"""

import hashlib
import shutil
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Final

from faultline.domain.contracts import Alert, Severity
from faultline.security.redaction import REDACTION_VERSION
from faultline.telemetry.metric_catalog import STEP, catalog_names
from faultline.telemetry.reference import data_windows
from faultline.telemetry.sampling import OK_TRACE_SAMPLE_PCT, select_traces
from faultline.telemetry.snapshot.format import SnapshotCase, SnapshotWindows, TriggerAlert
from faultline.telemetry.snapshot.store import SnapshotContents, write_snapshot
from faultline.telemetry.types import (
    ChangeEvent,
    LogRecord,
    Series,
    SeriesPoint,
    SpanRecord,
    TopologyEdge,
)

SNAPSHOT_ID: Final = "synthetic-payment-v1"
SNAPSHOTS_DIR: Final = Path(__file__).parent / "snapshots"
T0: Final = datetime(2026, 9, 27, 12, 0, tzinfo=UTC)
INCIDENT_END: Final = T0 + timedelta(minutes=10)
RECORDED_AT: Final = INCIDENT_END + timedelta(minutes=5)
DECOY_AT: Final = T0 - timedelta(minutes=8)
ALERT_FINGERPRINT: Final = "a1b2c3d4e5f60718"  # the case's alert
ALERT_STARTS_AT: Final = T0 + timedelta(minutes=2)
SERVICES: Final = ("cart", "checkout", "frontend", "payment", "product-catalog")
EDGES: Final = (
    ("checkout", "cart", 1800),
    ("checkout", "payment", 600),
    ("frontend", "checkout", 600),
    ("frontend", "product-catalog", 5400),
)
# Every extent comes from the case's alert (ADR 0010): series from 2 h 15 min before it, events
# from 47 minutes before it, all ending 5 minutes after it, while the fault is still on.
METRICS_WINDOW, EVENTS_WINDOW = data_windows(ALERT_STARTS_AT)
REPLAY_NOW: Final = EVENTS_WINDOW.end
WINDOWS: Final = SnapshotWindows.around(T0, INCIDENT_END).model_copy(
    update={"history": METRICS_WINDOW}
)


def wobble(*key: object) -> float:
    """A deterministic value in [-1, 1) standing in for noise."""
    digest = hashlib.sha256(repr(key).encode()).digest()
    return int.from_bytes(digest[:4], "big") / 2**31 - 1.0


def level(metric: str, service: str, ts: datetime) -> float:
    after = ts >= T0
    follows = ts >= T0 + timedelta(seconds=30)
    base = {
        "rps": 20.0,
        "error_ratio": 0.002,
        "latency_p50_ms": 12.0,
        "latency_p95_ms": 40.0,
        "latency_p99_ms": 90.0,
        "cpu_cores": 0.05,
        "memory_bytes": 120e6,
    }[metric]
    if metric == "error_ratio" and service == "payment" and after:
        base = 0.5
    elif metric == "error_ratio" and service == "checkout" and follows:
        base = 0.3
    elif metric.startswith("latency") and service == "checkout" and follows:
        base *= 3
    return round(base * (1 + 0.05 * wobble(metric, service, ts)), 6)


def series() -> list[Series]:
    steps = int((WINDOWS.history.end - WINDOWS.history.start) / STEP)
    times = [WINDOWS.history.start + index * STEP for index in range(steps + 1)]
    return [
        Series(
            metric=metric,
            service=service,
            points=tuple(SeriesPoint(ts=ts, value=level(metric, service, ts)) for ts in times),
        )
        for metric in catalog_names()
        for service in SERVICES
    ]


def spans() -> list[SpanRecord]:
    events = EVENTS_WINDOW
    records: list[SpanRecord] = []
    ts = events.start
    index = 0
    while ts < events.end:
        trace_id = hashlib.sha256(f"trace-{index}".encode()).hexdigest()[:32]
        failed = ts >= T0 and index % 2 == 0
        chain = (("frontend", "GET /api/checkout"), ("checkout", "PlaceOrder"),
                 ("payment", "Charge"))  # fmt: skip
        parent: str | None = None
        for depth, (service, operation) in enumerate(chain):
            span_id = hashlib.sha256(f"span-{index}-{depth}".encode()).hexdigest()[:16]
            records.append(
                SpanRecord(
                    trace_id=trace_id,
                    span_id=span_id,
                    parent_span_id=parent,
                    service=service,
                    operation=operation,
                    start_ts=ts + timedelta(milliseconds=depth),
                    duration_ms=round(30.0 - 8 * depth + 5 * wobble(index, depth), 3),
                    status_code="error" if failed else "ok",
                    attrs={"http.status_code": "500"} if failed and depth == 0 else {},
                )
            )
            parent = span_id
        ts += timedelta(seconds=10)
        index += 1
    return select_traces(records, OK_TRACE_SAMPLE_PCT)


def logs() -> list[LogRecord]:
    events = EVENTS_WINDOW
    minutes = int((events.end - events.start) / timedelta(minutes=1))
    records = [
        LogRecord(
            ts=events.start + timedelta(minutes=minute),
            service="checkout",
            severity="info",
            body="order placed",
            attrs={},
            trace_id=None,
        )
        for minute in range(0, minutes, 2)
    ]
    records += [
        LogRecord(
            ts=T0 + timedelta(seconds=20 * index + 5),
            service="payment",
            severity="error",
            body="charge failed: payment processor returned 500 (paymentFailure)",
            attrs={"app.payment.amount": "42.00"},
            trace_id=None,
        )
        for index in range(30)
        if T0 + timedelta(seconds=20 * index + 5) <= events.end
    ]
    return records


def contents() -> SnapshotContents:
    return SnapshotContents(
        case=SnapshotCase(
            case_id=SNAPSHOT_ID,
            demo_version="3.1.0",
            t0=T0,
            windows=WINDOWS,
            decoy_times=(DECOY_AT,),
            scenario={"flag": "paymentFailure", "variant": "50%"},
            trigger_alert=TriggerAlert(fingerprint=ALERT_FINGERPRINT, starts_at=ALERT_STARTS_AT),
        ),
        series=series(),
        spans=spans(),
        logs=logs(),
        alerts=[
            Alert(
                fingerprint=ALERT_FINGERPRINT,
                name="FaultlineErrorRatioHigh",
                severity=Severity.SEV2,
                service="checkout",
                labels={"service_name": "checkout"},
                annotations={
                    "summary": "checkout: error ratio of server spans above 5% for 1 minute"
                },
                starts_at=ALERT_STARTS_AT,
                source="replay",
            )
        ],
        changes=[
            ChangeEvent(
                id="chg-flag-0001",
                kind="flag",
                target="paymentFailure",
                service="payment",
                description="paymentFailure: off -> 50%",
                author=None,
                ts_earliest=T0 - timedelta(seconds=20),
                ts_latest=T0,
                observed_at=T0 + timedelta(seconds=1),
            ),
            ChangeEvent(
                id="chg-config-0002",
                kind="config",
                target="cart.cache_ttl",
                service="cart",
                description="cart cache TTL 60s -> 90s",
                author="ops",
                ts_earliest=DECOY_AT,
                ts_latest=DECOY_AT,
                observed_at=DECOY_AT,
            ),
        ],
        topology=[
            TopologyEdge(caller=caller, callee=callee, calls=calls)
            for caller, callee, calls in EDGES
        ],
    )


def write(cases_dir: Path) -> None:
    write_snapshot(
        cases_dir,
        contents(),
        recorded_at=RECORDED_AT,
        redaction_version=REDACTION_VERSION,
        ok_trace_sample_pct=OK_TRACE_SAMPLE_PCT,
    )


def main() -> None:
    with tempfile.TemporaryDirectory() as scratch:
        write(Path(scratch))
        target = SNAPSHOTS_DIR / SNAPSHOT_ID
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(Path(scratch) / SNAPSHOT_ID, target)
    sys.stdout.write(f"wrote {target}\n")


if __name__ == "__main__":
    main()
