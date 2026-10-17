"""M1 acceptance criterion 1 on the running demo: every v1 tool gives the same digest and
`full_result_sha256` live and on the replay of the snapshot recorded from it, and the injected
fault is visible in a digest (`test_the_injected_fault_is_visible`).

Run right after `faultline snapshot record` (M1 plan, "Acceptance criteria"), with the demo still
up: `FAULTLINE_PARITY_SNAPSHOT=<id> make test-demo` (default id `m1-parity-001`). Jaeger's memory
store forgets its oldest traces, so the live side must still hold the event window: run it
within minutes of the recording. Both sides get the context the agent side builds from the case's
alert (ADR 0010); the test reads the case only to choose its calls' windows. Skipped when the
demo or the snapshot is missing. No paid API.

Live trace tools read every trace of their window (ADR 0006), which takes tens of seconds over
the incident window at the demo's load: the calls get a 300 s timeout here, and the report
prints each side's time.
"""

import json
import os
from collections.abc import AsyncIterator
from datetime import datetime

import httpx2
import pytest
from pydantic import TypeAdapter

from faultline.config.settings import Settings
from faultline.domain.base import TimeWindow
from faultline.domain.calls import AnyToolCall, ToolCall
from faultline.domain.errors import SnapshotError
from faultline.ledger import db
from faultline.telemetry.live.backend import LiveBackend, open_live_backend
from faultline.telemetry.replay.backend import ReplayBackend
from faultline.telemetry.snapshot.format import SnapshotCase
from faultline.telemetry.snapshot.store import load_snapshot
from faultline.tools import parity
from faultline.tools.catalog import TELEMETRY_TOOLS, default_registry
from faultline.tools.evidence import InMemoryEvidenceSink
from faultline.tools.investigation import alert_context, replay_now
from faultline.tools.signal import error_ratio_signals, fault_visible

pytestmark = [pytest.mark.live, pytest.mark.demo]

SNAPSHOT = os.environ.get("FAULTLINE_PARITY_SNAPSHOT", "m1-parity-001")
SERVICE = os.environ.get("FAULTLINE_PARITY_SERVICE", "payment")  # paymentFailure at T0
CALLS: TypeAdapter[AnyToolCall] = TypeAdapter(ToolCall)
TIMEOUT_SECONDS = 300.0


def _window(window: TimeWindow) -> dict[str, str]:
    return {"start": window.start.isoformat(), "end": window.end.isoformat()}


@pytest.fixture
async def live() -> AsyncIterator[LiveBackend]:
    settings = Settings()
    try:
        async with httpx2.AsyncClient(timeout=3.0, trust_env=False) as probe:
            await probe.get(f"{str(settings.jaeger_url).rstrip('/')}/api/v3/services")
    except httpx2.HTTPError:
        pytest.skip("the demo is not running (`make demo-up`)")
    engine = db.create_engine(settings)
    backend = open_live_backend(settings, engine)
    try:
        yield backend
    finally:
        await backend.aclose()
        await engine.dispose()


@pytest.fixture
def replay() -> ReplayBackend:
    try:
        return ReplayBackend.open(Settings().cases_dir, SNAPSHOT)
    except SnapshotError as error:
        pytest.skip(f"no snapshot {SNAPSHOT} to compare with ({error})")


def _case() -> SnapshotCase:
    """The evaluation side reads the case to choose its calls; the tools never do (ADR 0010)."""
    return load_snapshot(Settings().cases_dir, SNAPSHOT).case


def _alert_start(replay: ReplayBackend) -> datetime:
    """The start of the case's alert, from which both sides derive their windows."""
    trigger = _case().trigger_alert
    assert trigger is not None, "the recorder names the case's alert"
    [alert] = [
        a
        for a in replay.snapshot.alerts
        if (a.fingerprint, a.starts_at) == (trigger.fingerprint, trigger.starts_at)
    ]
    return alert.starts_at


def _incident(replay: ReplayBackend) -> TimeWindow:
    """The case's incident window up to the end of the data, 5 minutes after the alert, while
    the fault is still on (ADR 0010): a window past it would end in the future of the replay."""
    incident = _case().windows.incident
    end = min(incident.end, replay.snapshot.meta.extents.events.end)
    return TimeWindow(start=incident.start, end=end)


async def _calls(replay: ReplayBackend) -> dict[str, AnyToolCall]:
    incident, control = _window(_incident(replay)), _window(_case().windows.control)
    errors = await replay.find_spans(_incident(replay), errors_only=True, limit=1000)
    roots = [span for span in errors if span.parent_span_id is None]
    assert roots, "the snapshot holds an error trace in the incident window"
    root = roots[len(roots) // 2]  # from the middle: no span of it arrives after recording
    payloads = {
        "metrics_service_kpis": {"tool": "metrics.service_kpis", "service": SERVICE,
                                 "window": incident},
        "metrics_compare": {"tool": "metrics.compare", "service": SERVICE, "metric": "error_ratio",
                            "window": incident, "baseline": control},
        "metrics_top_anomalies": {"tool": "metrics.top_anomalies", "window": incident, "k": 10},
        "changes_recent": {"tool": "changes.recent", "window": incident, "service": None},
        "topology_graph": {"tool": "topology.graph"},
        "topology_neighbors": {"tool": "topology.neighbors", "service": SERVICE, "depth": 2},
        "topology_blast_radius": {"tool": "topology.blast_radius", "service": SERVICE,
                                  "depth": 3},
        "status_upstream": {"tool": "status.upstream", "provider": "stripe"},
        "logs_templates": {"tool": "logs.templates", "service": SERVICE, "window": incident,
                           "min_level": "info", "k": 10},
        "logs_new_templates": {"tool": "logs.new_templates", "window": incident,
                               "baseline": control, "k": 10},
        "logs_search": {"tool": "logs.search", "service": SERVICE, "text": "error",
                        "window": incident, "limit": 20},
        "traces_error_hotspots": {"tool": "traces.error_hotspots", "window": incident, "k": 10},
        "traces_latency_breakdown": {"tool": "traces.latency_breakdown", "service": root.service,
                                     "operation": root.operation, "window": incident,
                                     "baseline": control},
        "traces_get": {"tool": "traces.get", "trace_id": root.trace_id},
    }  # fmt: skip
    return {name: CALLS.validate_python(payload) for name, payload in payloads.items()}


async def test_every_v1_tool_identical_live_and_replay(
    live: LiveBackend, replay: ReplayBackend
) -> None:
    calls = await _calls(replay)
    assert {call.tool for call in calls.values()} == set(TELEMETRY_TOOLS)
    results = await parity.compare(
        calls,
        live,
        replay,
        alert_start=_alert_start(replay),
        now=replay_now(replay.snapshot),
        timeout_seconds=TIMEOUT_SECONDS,
    )
    report = parity.report(results)
    print(f"\nparity of {SNAPSHOT}:\n{report}")
    assert all(result.left.outcome == "ok" for result in results), report
    assert all(result.identical for result in results), report


SIGNAL_SERVICES = ("payment", "checkout")


async def test_the_injected_fault_is_visible(replay: ReplayBackend) -> None:
    """Parity proves nothing if the fault does not show: `paymentFailure` at 50% must pass the
    rule fixed before the run (`faultline.tools.signal`) on the recorded snapshot. The digests
    are identical live (the parity test above), so the replay side is enough."""
    incident, control = _window(_incident(replay)), _window(_case().windows.control)
    results = {}
    for service in SIGNAL_SERVICES:
        sink = InMemoryEvidenceSink()
        context = alert_context(
            _alert_start(replay), replay_now(replay.snapshot), investigation_id=f"signal-{service}",
            agent="cli", backend=replay, sink=sink,
        )  # fmt: skip
        result = await default_registry().call(
            context,
            CALLS.validate_python(
                {"tool": "metrics.compare", "service": service, "metric": "error_ratio",
                 "window": incident, "baseline": control}
            ),
        )  # fmt: skip
        print(f"\n{result.digest}")
        row = next(row for row in sink.rows if row.id == result.evidence_id)
        results[service] = json.loads(await sink.full_result(row.full_result_ref))
    signals = error_ratio_signals(results)
    print("\n".join(f"{s.service}: delta {s.delta} z {s.robust_z} visible {s.visible}"
                    for s in signals))  # fmt: skip
    assert fault_visible(signals), signals
