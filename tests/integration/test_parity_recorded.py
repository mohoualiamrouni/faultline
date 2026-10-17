"""M1 acceptance criterion 1, CI guard: record a snapshot through the live readers, replay it, and
every v1 tool gives the same digest and `full_result_sha256` in both modes (M1 slice 7).

Two fake demos stand in for the running one (`tests/fixtures/fake_demo.py`):
- the HTTP exchanges recorded on the demo on 2026-10-10 (real response shapes; few data: the
  committed copy keeps one trace per Jaeger search and 20 records per OpenSearch page);
- the synthetic snapshot written out in each backend's format, which covers every window. Jaeger's
  search depth and the exporter's log chunk limit are lowered so the splitting paths run.

The trace coverage guard is off in both (`min_trace_coverage=0`): the recording holds traces only
from 18:10:55, and the synthetic snapshot keeps about one trace a minute after sampling, so a
first-chunk ratio means nothing here. `test_exporter.py` tests the guard.
"""

import functools
from datetime import datetime
from pathlib import Path

import pytest
from pydantic import TypeAdapter

from faultline.domain.base import TimeWindow
from faultline.domain.calls import AnyToolCall, ToolCall
from faultline.domain.contracts import Alert, Severity
from faultline.telemetry.live import jaeger
from faultline.telemetry.reference import data_windows, reference_window
from faultline.telemetry.replay.backend import ReplayBackend
from faultline.telemetry.snapshot import exporter
from faultline.telemetry.snapshot.exporter import ExportOptions, record_snapshot
from faultline.telemetry.snapshot.format import SnapshotCase, SnapshotWindows
from faultline.telemetry.snapshot.store import load_snapshot
from faultline.telemetry.timeparse import from_iso8601
from faultline.telemetry.types import ChangeEvent
from faultline.tools import parity
from faultline.tools.catalog import TELEMETRY_TOOLS
from faultline.tools.investigation import replay_now
from tests.fixtures import synthetic_snapshot as synthetic
from tests.fixtures.fake_demo import FakeDemo
from tests.unit.tools.conftest import TOOL_CALLS

pytestmark = pytest.mark.integration

RECORDING = Path(__file__).resolve().parents[1] / "fixtures" / "http" / "demo-3.1.0-2026-10-10"
CALLS: TypeAdapter[AnyToolCall] = TypeAdapter(ToolCall)
NO_GUARD = ExportOptions(min_trace_coverage=0.0)


def _at(text: str) -> datetime:
    return from_iso8601(f"2026-10-10T{text}Z")


def _window(start: str, end: str) -> dict[str, str]:
    return {"start": _at(start).isoformat(), "end": _at(end).isoformat()}


# The recording: logs from 18:07:15 to 18:09:43, spans from 18:10:55 to 18:13:57, catalog series
# from 18:07:15 to 18:13:45, flag changes at 18:08:46 and 18:13:46. `productCatalogFailure` was
# turned on at 18:08:45. The case below is cut to fit the data, not to label anything: its alert,
# at 18:26, puts the reference window (17:54 to 18:14, ADR 0010) over the recorded traces, so the
# service graph is not empty, and the events' range (17:39 to 18:31) covers every call. The
# recorder takes the data up to 5 minutes after the alert and refuses a case whose incident does
# not outlast it, so the incident runs to 18:32; the history is the catalog series' extent.
REC_T0 = _at("18:14:00")
REC_ALERT = Alert(
    fingerprint="0123456789abcdef", name="FaultlineErrorRatioHigh", severity=Severity.SEV3,
    service="product-catalog", labels={"service_name": "product-catalog"}, annotations={},
    starts_at=_at("18:26:00"), source="alertmanager",
)  # fmt: skip
REC_WINDOWS = SnapshotWindows(
    history=data_windows(REC_ALERT.starts_at)[0],
    control=TimeWindow(start=_at("17:50:00"), end=_at("18:12:40")),
    incident=TimeWindow(start=_at("18:12:40"), end=_at("18:32:00")),
)
REC_NOW = _at("18:32:00")  # 30 s of settling after the data's end


def _recorded_calls(trace_id: str, entry: tuple[str, str]) -> dict[str, AnyToolCall]:
    incident, control = _window("18:12:40", "18:14:00"), _window("18:07:00", "18:12:40")
    payloads = {
        "metrics_service_kpis": {"tool": "metrics.service_kpis", "service": "product-catalog",
                                 "window": _window("18:09:00", "18:13:45")},
        "metrics_compare": {"tool": "metrics.compare", "service": "product-catalog",
                            "metric": "error_ratio", "window": _window("18:09:00", "18:13:45"),
                            "baseline": _window("18:07:15", "18:08:45")},
        "metrics_top_anomalies": {"tool": "metrics.top_anomalies",
                                  "window": _window("18:09:00", "18:13:45"), "k": 5},
        "changes_recent": {"tool": "changes.recent", "window": _window("18:07:00", "18:14:00"),
                           "service": None},
        "topology_graph": {"tool": "topology.graph"},
        "topology_neighbors": {"tool": "topology.neighbors", "service": "checkout", "depth": 2},
        "topology_blast_radius": {"tool": "topology.blast_radius", "service": "product-catalog",
                                  "depth": 2},
        "status_upstream": {"tool": "status.upstream", "provider": "stripe"},
        "logs_templates": {"tool": "logs.templates", "service": "product-catalog",
                           "window": control, "min_level": "info", "k": 5},
        "logs_new_templates": {"tool": "logs.new_templates",
                               "window": _window("18:08:45", "18:11:00"),
                               "baseline": _window("18:07:00", "18:08:45"), "k": 5},
        "logs_search": {"tool": "logs.search", "service": "product-catalog", "text": "product",
                        "window": control, "limit": 10},
        "traces_error_hotspots": {"tool": "traces.error_hotspots",
                                  "window": _window("18:10:00", "18:14:00"), "k": 5},
        "traces_latency_breakdown": {"tool": "traces.latency_breakdown", "service": entry[0],
                                     "operation": entry[1], "window": incident,
                                     "baseline": _window("18:10:00", "18:12:40")},
        "traces_get": {"tool": "traces.get", "trace_id": trace_id},
    }  # fmt: skip
    return {name: CALLS.validate_python(payload) for name, payload in payloads.items()}


def _assert_identical(results: list[parity.ParityResult]) -> None:
    assert {result.tool for result in results} == set(TELEMETRY_TOOLS)  # every v1 tool
    report = parity.report(results)
    assert all(result.identical for result in results), report
    assert all(result.left.outcome == "ok" for result in results), report


async def test_every_v1_tool_identical_on_the_recorded_demo(tmp_path: Path) -> None:
    demo = FakeDemo.from_recording(RECORDING)
    demo.add_alert(REC_ALERT)
    case = SnapshotCase(case_id="m1-recorded", demo_version="3.1.0", t0=REC_T0, windows=REC_WINDOWS)
    changes = TypeAdapter(list[ChangeEvent]).validate_json((RECORDING / "changes.json").read_text())
    live = demo.live_backend(changes)
    try:
        await record_snapshot(
            live, demo.alertmanager(), case, tmp_path, now=REC_NOW, options=NO_GUARD
        )
        replay = ReplayBackend.open(tmp_path, case.case_id)
        spans = await replay.find_spans(replay.snapshot.meta.extents.events, limit=1000)
        assert spans, "the recording's kept traces reached the snapshot"
        root = next(span for span in spans if span.parent_span_id is None)
        calls = _recorded_calls(root.trace_id, (root.service, root.operation))
        now = replay_now(replay.snapshot)
        results = await parity.compare(
            calls, live, replay, alert_start=REC_ALERT.starts_at, now=now
        )
        topology = await replay.topology(reference_window(REC_ALERT.starts_at))
        recorded_changes = await replay.list_changes(replay.snapshot.meta.extents.metrics)
    finally:
        await live.aclose()
    _assert_identical(results)
    assert topology, "the reference window holds whole traces"
    assert len(recorded_changes) == len(changes) == 2


async def test_synthetic_round_trip_is_identical_and_loses_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(jaeger, "SEARCH_DEPTH", 3)  # forces the search to split its windows
    monkeypatch.setattr(exporter, "LOG_CHUNK_LIMIT", 4)  # and the log export to split chunks
    original = synthetic.contents()
    demo = FakeDemo.from_contents(original.series, original.spans, original.logs, original.alerts)
    live = demo.live_backend(original.changes)
    try:
        await record_snapshot(
            live,
            demo.alertmanager(),
            original.case,
            tmp_path,
            now=synthetic.RECORDED_AT,
            options=NO_GUARD,
        )
        exported = ReplayBackend.open(tmp_path, synthetic.SNAPSHOT_ID)
        calls = {name: CALLS.validate_python(payload) for name, payload in TOOL_CALLS.items()}
        compare = functools.partial(
            parity.compare, alert_start=synthetic.ALERT_STARTS_AT, now=synthetic.REPLAY_NOW
        )
        live_vs_exported = await compare(calls, live, exported)
        reference = ReplayBackend.open(synthetic.SNAPSHOTS_DIR, synthetic.SNAPSHOT_ID)
        exported_vs_reference = await compare(calls, exported, reference)
    finally:
        await live.aclose()
    _assert_identical(live_vs_exported)
    # The fake Jaeger computes the service graph from the sampled spans, while the reference
    # snapshot stores hand-written call counts: topology differs by construction.
    lost = [
        r for r in exported_vs_reference if not r.identical and not r.tool.startswith("topology")
    ]
    assert not lost, parity.report(exported_vs_reference)
    assert any(r.url.params.get("query.searchDepth") == "3" for r in demo.requests)
    split = [r for r in demo.requests if r.url.path.endswith("/api/v3/traces")]
    assert len(split) > len({r.url.params["query.serviceName"] for r in split}) * 42
    loaded = load_snapshot(tmp_path, synthetic.SNAPSHOT_ID)
    assert loaded.case == original.case
    assert loaded.data.meta.redaction_version == "3"
    assert len(loaded.data.changes) == len(original.changes)
    assert [a.fingerprint for a in loaded.data.alerts] == [a.fingerprint for a in original.alerts]
