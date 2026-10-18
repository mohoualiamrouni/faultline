"""The snapshot exporter's guards and the snapshot writer's checks (M1 slice 7)."""

import asyncio
import hashlib
import itertools
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from faultline.domain.base import TimeWindow
from faultline.domain.contracts import Alert, Severity
from faultline.domain.errors import CaseRefused, SnapshotError
from faultline.security.redaction import REDACTION_VERSION
from faultline.telemetry.metric_catalog import STEP, align
from faultline.telemetry.reference import anchor, data_windows, reference_window
from faultline.telemetry.replay.backend import ReplayBackend
from faultline.telemetry.snapshot.exporter import (
    REFUSALS_FILE,
    ExportOptions,
    check_trace_coverage,
    chunks,
    coverage,
    default_case,
    host_swap,
    record_snapshot,
    trigger_alert,
)
from faultline.telemetry.snapshot.format import MIN_HISTORY, DataMeta, HostSwap, SwapActivity
from faultline.telemetry.snapshot.host import HostSample
from faultline.telemetry.snapshot.store import (
    SnapshotContents,
    load_snapshot,
    load_snapshot_data,
    write_snapshot,
)
from faultline.telemetry.types import ChangeEvent, SpanRecord
from tests.fixtures import synthetic_snapshot as synthetic
from tests.fixtures.fake_demo import FakeDemo

T0 = datetime(2026, 10, 11, 12, 0, 7, tzinfo=UTC)
END = T0 + timedelta(minutes=10)
NOW = END + timedelta(minutes=2)


def _alert(name: str, starts_at: datetime, fingerprint: str) -> Alert:
    return Alert(
        fingerprint=fingerprint, name=name, severity=Severity.SEV3, service="payment",
        labels={"service_name": "payment"}, annotations={}, starts_at=starts_at,
        source="alertmanager",
    )  # fmt: skip


# The incident's alert: its start sets the service graph's window (ADR 0010).
ALERT = _alert("FaultlineErrorRatioHigh", T0 + timedelta(minutes=2, seconds=13), "0123456789abcdef")


def _span(index: int, start: datetime) -> SpanRecord:
    return SpanRecord(
        trace_id=hashlib.sha256(f"t{index}".encode()).hexdigest()[:32],
        span_id=hashlib.sha256(f"s{index}".encode()).hexdigest()[:16],
        parent_span_id=None,
        service="frontend",
        operation="GET /",
        start_ts=start,
        duration_ms=1.0,
        status_code="error",
        attrs={},
    )


def test_default_case_widens_history_to_the_grid() -> None:
    case = default_case("c1", T0, END, "3.1.0", {"flag": "paymentFailure"})
    history = case.windows.history
    assert align(history, STEP) == history
    assert history.start <= T0 - MIN_HISTORY
    assert history.end >= END
    assert case.windows.control == TimeWindow(
        start=T0 - timedelta(minutes=32), end=T0 - timedelta(minutes=12)
    )
    assert case.scenario == {"flag": "paymentFailure"}


@given(
    st.integers(min_value=0, max_value=10**6),
    st.integers(min_value=1, max_value=10**6),
    st.integers(min_value=1, max_value=500),
)
def test_chunks_tile_the_window(offset: int, length: int, pieces_wanted: int) -> None:
    start = T0 + timedelta(microseconds=offset)
    window = TimeWindow(start=start, end=start + timedelta(microseconds=length))
    size = max(1, length // pieces_wanted)
    pieces = chunks(window, timedelta(microseconds=size))
    assert pieces[0].start == window.start
    assert pieces[-1].end == window.end
    assert all(a.end == b.start for a, b in itertools.pairwise(pieces))
    assert all(p.end - p.start <= timedelta(microseconds=size) for p in pieces)


def test_coverage() -> None:
    assert coverage([10, 20, 20, 20]) == 0.5
    assert coverage([0, 0, 0]) is None
    assert coverage([]) is None
    check_trace_coverage([10, 20, 20, 20], 0.5)
    check_trace_coverage([0, 0], 0.0)  # off
    with pytest.raises(SnapshotError, match="no longer holds the start"):
        check_trace_coverage([3, 20, 20, 20], 0.5)
    with pytest.raises(SnapshotError, match="no trace in the control window"):
        check_trace_coverage([0, 0, 0], 0.5)


async def _record(demo: FakeDemo, tmp_path: Path, **options: object) -> None:
    demo.add_alert(ALERT)
    live = demo.live_backend()
    try:
        await record_snapshot(
            live,
            demo.alertmanager(),
            default_case("c1", T0, END, "3.1.0"),
            tmp_path,
            now=options.pop("now", NOW),  # type: ignore[arg-type]
            faultline_commit=options.pop("faultline_commit", None),  # type: ignore[arg-type]
            host_samples=options.pop("host_samples", None),  # type: ignore[arg-type]
            options=ExportOptions(**options),  # type: ignore[arg-type]
        )
    finally:
        await live.aclose()


async def test_data_that_has_not_settled_is_refused(tmp_path: Path) -> None:
    """The data ends 5 minutes after the case's alert (ADR 0010); its last points need time."""
    _, events = data_windows(ALERT.starts_at)
    with pytest.raises(SnapshotError, match="record at least 30 s after that"):
        await _record(FakeDemo(), tmp_path, now=events.end + timedelta(seconds=10))
    assert not (tmp_path / "c1").exists()


def _journal(cases_dir: Path) -> list[dict[str, object]]:
    lines = (cases_dir / REFUSALS_FILE).read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines]


@pytest.mark.parametrize(
    ("after_t0", "incident_end", "reason"),
    [
        (timedelta(minutes=13), T0 + timedelta(minutes=30), "alert_after_12_min"),
        (timedelta(minutes=6), END, "fault_off_within_5_min"),
        (None, END, "no_incident_alert"),
    ],
)
async def test_every_refused_case_is_journaled_with_its_reason(
    tmp_path: Path, after_t0: timedelta | None, incident_end: datetime, reason: str
) -> None:
    """A refusal decides which faults reach the dataset: it is logged and appended to the
    journal, never dropped in silence (owner, 2026-10-18)."""
    demo = FakeDemo()
    if after_t0 is not None:
        demo.add_alert(_alert("FaultlineErrorRatioHigh", T0 + after_t0, "0123456789abcdef"))
    live = demo.live_backend()
    case = default_case("c1", T0, incident_end, "3.1.0").model_copy(
        update={"scenario": {"flag": "paymentFailure"}}
    )
    try:
        with pytest.raises(CaseRefused):
            await record_snapshot(
                live, demo.alertmanager(), case, tmp_path, now=T0 + timedelta(minutes=40)
            )
    finally:
        await live.aclose()
    [entry] = _journal(tmp_path)
    delay = None if after_t0 is None else after_t0.total_seconds()
    assert (entry["case_id"], entry["reason"], entry["alert_delay_s"]) == ("c1", reason, delay)
    assert entry["t0"] == T0.isoformat()
    assert entry["scenario"] == {"flag": "paymentFailure"}
    assert not (tmp_path / "c1").exists()


def _sample(end: datetime, swap_in: int = 0, swap_out: int = 0) -> HostSample:
    return HostSample(end=end, seconds=60, swap_in_kib=swap_in, swap_out_kib=swap_out)


async def test_the_hosts_swap_activity_is_written_over_the_cases_windows(tmp_path: Path) -> None:
    """Over the reference window of the case's alert and over the incident window cut at the
    data's end, A' + 5 min (owner, 2026-10-18): an annotation of data quality, never a refusal,
    and no part of what the agent side reads."""
    grid = anchor(ALERT.starts_at)
    samples = [
        _sample(grid - timedelta(minutes=22), swap_out=2048),  # in the reference window
        _sample(grid - timedelta(minutes=7)),  # between the two windows
        _sample(grid + timedelta(minutes=3), swap_in=4),  # in the incident
        _sample(grid + timedelta(minutes=5, seconds=30), swap_in=16385),  # straddles the end
        _sample(grid + timedelta(minutes=7), swap_in=64),  # in the case's incident, after the data
    ]
    await _record(FakeDemo.from_contents(spans=_steady_spans()), tmp_path, host_samples=samples)
    loaded = load_snapshot(tmp_path, "c1")
    assert loaded.case.windows.incident.end > grid + timedelta(minutes=5)  # the cut binds
    assert loaded.meta.host_swap == HostSwap(
        latency_degraded_above_kib_per_min=16384,
        latency_degraded=True,  # the straddling minute swapped more than 16 MiB
        reference_window=SwapActivity(
            samples=1,
            swapped_in_kib=0,
            swapped_out_kib=2048,
            peak_kib_per_min=2048,
            active=True,
            latency_degraded=False,
        ),
        incident=SwapActivity(
            samples=2,
            swapped_in_kib=16389,
            swapped_out_kib=0,
            peak_kib_per_min=16385,
            active=True,
            latency_degraded=True,
        ),
    )
    assert "host_swap" not in DataMeta.model_fields
    assert '"host_swap"' in (tmp_path / "c1" / "meta.json").read_text(encoding="utf-8")
    await _record(FakeDemo.from_contents(spans=_steady_spans()), tmp_path / "unsampled")
    assert load_snapshot(tmp_path / "unsampled", "c1").meta.host_swap is None


def test_the_hosts_swap_activity_needs_the_cases_alert() -> None:
    with pytest.raises(SnapshotError, match="needs the case's alert"):
        host_swap([], default_case("c1", T0, END, "3.1.0"))


async def test_an_alert_too_late_to_see_the_fault_is_refused(tmp_path: Path) -> None:
    """At A + 5 min the fault must still be on, or the data would show the recovery."""
    late = _alert("FaultlineErrorRatioHigh", END - timedelta(minutes=4), "0123456789abcdef")
    demo = FakeDemo()
    demo.add_alert(late)
    live = demo.live_backend()
    try:
        with pytest.raises(SnapshotError, match="did not start more than 5 minutes before the"):
            await record_snapshot(
                live, demo.alertmanager(), default_case("c1", T0, END, "3.1.0"), tmp_path,
                now=END + timedelta(minutes=5),
            )  # fmt: skip
    finally:
        await live.aclose()


async def test_a_window_jaeger_has_partly_forgotten_is_refused(tmp_path: Path) -> None:
    """Traces every 10 s, except in the first minute of the control window: as the memory store
    looks once it has dropped its oldest traces."""
    control_start = T0 - timedelta(minutes=32)
    spans = [_span(i, control_start + timedelta(seconds=10 * i)) for i in range(6, 6 * 42)]
    with pytest.raises(SnapshotError, match="no longer holds the start"):
        await _record(FakeDemo.from_contents(spans=spans), tmp_path)
    assert not (tmp_path / "c1").exists()


async def test_a_change_observed_after_the_data_ends_is_not_recorded(tmp_path: Path) -> None:
    """The feed as it stood at the replay's "now": a source that logs late would otherwise show
    its change early (evaluation review, 2026-10-17)."""
    _, events = data_windows(ALERT.starts_at)

    def change(name: str, observed_at: datetime) -> ChangeEvent:
        return ChangeEvent(
            id=f"chg-{name}", kind="config", target=name, service="cart",
            description=f"{name} changed", author=None, ts_earliest=T0, ts_latest=T0,
            observed_at=observed_at,
        )  # fmt: skip

    demo = FakeDemo.from_contents(spans=_steady_spans())
    demo.add_alert(ALERT)
    live = demo.live_backend([change("on-time", events.end), change("late", events.end + STEP)])
    try:
        await record_snapshot(
            live, demo.alertmanager(), default_case("c1", T0, END, "3.1.0"), tmp_path, now=NOW,
            options=ExportOptions(),
        )  # fmt: skip
    finally:
        await live.aclose()
    assert [c.id for c in load_snapshot_data(tmp_path, "c1").changes] == ["chg-on-time"]


def _steady_spans(**update: object) -> list[SpanRecord]:
    """A trace every 10 s over the events the case's alert anchors."""
    _, events = data_windows(ALERT.starts_at)
    count = int((events.end - events.start) / timedelta(seconds=10))
    return [
        _span(i, events.start + timedelta(seconds=10 * i)).model_copy(update=update)
        for i in range(count)
    ]


async def test_a_window_jaeger_holds_whole_is_recorded(tmp_path: Path) -> None:
    spans = _steady_spans()
    await _record(FakeDemo.from_contents(spans=spans), tmp_path, faultline_commit="ab" * 20)
    replay = ReplayBackend.open(tmp_path, "c1")
    assert replay.snapshot.meta.redaction_version == REDACTION_VERSION
    found = await replay.find_spans(replay.snapshot.meta.extents.events, limit=1000)
    assert len(found) == len(spans)
    loaded = load_snapshot(tmp_path, "c1")  # the evaluation side's view
    assert loaded.meta.faultline_commit == "ab" * 20  # the recording code, in meta.json
    named = loaded.case.trigger_alert
    assert named is not None
    assert (named.fingerprint, named.starts_at) == (ALERT.fingerprint, ALERT.starts_at)
    metrics, events = data_windows(ALERT.starts_at)  # every extent from the alert alone
    assert loaded.data.meta.extents.topology == reference_window(ALERT.starts_at)
    assert (loaded.data.meta.extents.metrics, loaded.data.meta.extents.events) == (metrics, events)
    assert loaded.case.windows.history == metrics


WATCHDOG, RATIO = "FaultlineWatchdog", "FaultlineErrorRatioHigh"


@pytest.mark.parametrize(
    ("alerts", "chosen"),
    [
        # the watchdog and an alert that started before T0 never start the investigation
        ([(WATCHDOG, 1, "a" * 16), (RATIO, -60, "b" * 16), (RATIO, 180, "c" * 16),
          (RATIO, 120, "d" * 16)], "d" * 16),
        # equal starts: the smaller fingerprint, so the choice never depends on Alertmanager's order
        ([(RATIO, 120, "f" * 16), (RATIO, 120, "e" * 16)], "e" * 16),
    ],
)  # fmt: skip
def test_the_case_alert_is_the_first_one_from_t0(
    alerts: list[tuple[str, int, str]], chosen: str
) -> None:
    case = default_case("c1", T0, END, "3.1.0")
    found = [_alert(name, T0 + timedelta(seconds=s), fp) for name, s, fp in alerts]
    assert trigger_alert(found, case).fingerprint == chosen


def test_without_an_alert_from_t0_nothing_is_recorded(tmp_path: Path) -> None:
    case = default_case("c1", T0, END, "3.1.0")
    late = _alert("FaultlineErrorRatioHigh", END + timedelta(seconds=1), "bbbbbbbbbbbbbbbb")
    with pytest.raises(SnapshotError, match="nothing starts an investigation"):
        trigger_alert([_alert("FaultlineWatchdog", T0, "aaaaaaaaaaaaaaaa"), late], case)


async def test_the_service_graph_is_read_over_the_alert_reference_window(tmp_path: Path) -> None:
    demo = FakeDemo()
    await _record(demo, tmp_path, min_trace_coverage=0.0)  # no trace: only the graph matters
    [request] = [r for r in demo.requests if r.url.path.endswith("/api/dependencies")]
    reference = reference_window(ALERT.starts_at)
    assert int(request.url.params["endTs"]) == int(reference.end.timestamp() * 1000)
    assert int(request.url.params["lookback"]) == 20 * 60 * 1000


async def test_a_snapshot_over_the_size_cap_is_refused(tmp_path: Path) -> None:
    with pytest.raises(SnapshotError, match="more than the cap"):
        await _record(FakeDemo(), tmp_path, min_trace_coverage=0.0, max_bytes=100)
    assert not (tmp_path / "c1").exists()


def _contents(**overrides: object) -> SnapshotContents:
    base = synthetic.contents()
    return SnapshotContents(**({**base.__dict__, **overrides}))


def _write(tmp_path: Path, contents: SnapshotContents) -> None:
    write_snapshot(
        tmp_path,
        contents,
        recorded_at=synthetic.RECORDED_AT,
        redaction_version="3",
        ok_trace_sample_pct=10,
    )


def test_a_trace_may_reach_outside_the_event_window(tmp_path: Path) -> None:
    events = synthetic.EVENTS_WINDOW
    inside = _span(1, events.start + timedelta(seconds=1))
    before = _span(2, events.start - timedelta(seconds=5)).model_copy(
        update={"trace_id": inside.trace_id}
    )
    _write(tmp_path, _contents(spans=[inside, before]))
    assert len(ReplayBackend.open(tmp_path, synthetic.SNAPSHOT_ID).snapshot.parquet) == 3


def test_a_trace_entirely_outside_the_event_window_is_refused(tmp_path: Path) -> None:
    outside = _span(1, synthetic.EVENTS_WINDOW.start - timedelta(seconds=5))
    with pytest.raises(SnapshotError, match="no span inside the event window"):
        _write(tmp_path, _contents(spans=[outside]))


def test_changes_must_end_inside_the_history_window(tmp_path: Path) -> None:
    """An agent at "now" has not seen a change that ends later (ADR 0010)."""
    history = synthetic.METRICS_WINDOW
    ending = ChangeEvent(
        id="chg-ending", kind="flag", target="f", service=None, description="d", author=None,
        ts_earliest=history.end - timedelta(seconds=5), ts_latest=history.end,
        observed_at=history.end,
    )  # fmt: skip
    _write(tmp_path / "a", _contents(changes=[ending]))
    later = ending.model_copy(
        update={"ts_latest": history.end + timedelta(seconds=5),
                "observed_at": history.end + timedelta(seconds=6)}
    )  # fmt: skip
    with pytest.raises(SnapshotError, match="do not end inside the history window"):
        _write(tmp_path / "b", _contents(changes=[later]))


# Security review of slice 7 -------------------------------------------------------------------


def test_alert_names_and_services_are_stored_redacted() -> None:
    from faultline.domain.contracts import Alert, Severity
    from faultline.security.redaction import redactor
    from faultline.telemetry.snapshot.exporter import stored_alert

    alert = Alert(
        fingerprint="0123456789abcdef", name="DB password=hunter2 for ops@example.com",
        severity=Severity.SEV4, service="checkout token=abcd1234efgh5678", labels={},
        annotations={}, starts_at=T0, source="alertmanager",
    )  # fmt: skip
    stored = stored_alert(alert, redactor())
    assert "hunter2" not in stored.name
    assert "ops@example.com" not in stored.name
    assert stored.service is not None
    assert "abcd1234efgh5678" not in stored.service


async def test_a_name_redaction_would_change_is_not_stored(tmp_path: Path) -> None:
    spans = _steady_spans(service="svc-jane.doe@example.com")
    with pytest.raises(SnapshotError, match="1 service, target or graph name"):
        await _record(FakeDemo.from_contents(spans=spans), tmp_path)
    assert not await asyncio.to_thread(lambda: list(tmp_path.iterdir()))


@pytest.mark.parametrize("value", [float("nan"), -0.1, 1.5, float("inf")])
def test_the_coverage_option_must_be_a_share(value: float) -> None:
    with pytest.raises(ValueError, match="from 0 to 1"):
        ExportOptions(min_trace_coverage=value)


async def test_reading_stops_at_the_deadline(tmp_path: Path) -> None:
    demo = FakeDemo()
    demo.add_alert(ALERT)
    live = demo.live_backend()

    async def slow_search(window: TimeWindow, service: str | None = None) -> list[SpanRecord]:
        await asyncio.sleep(10)
        return []

    live.jaeger.search = slow_search  # type: ignore[method-assign]
    try:
        with pytest.raises(SnapshotError, match="took more than"):
            await record_snapshot(
                live,
                demo.alertmanager(),
                default_case("c1", T0, END, "3.1.0"),
                tmp_path,
                now=NOW,
                options=ExportOptions(deadline=timedelta(milliseconds=50)),
            )
    finally:
        await live.aclose()


def test_a_file_over_its_load_cap_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from faultline.telemetry.snapshot import store

    monkeypatch.setattr(store, "MAX_TEXT_BYTES", 10)
    with pytest.raises(SnapshotError, match="would be larger than 10 bytes"):
        _write(tmp_path, synthetic.contents())
    assert list(tmp_path.iterdir()) == []


def test_a_failed_write_leaves_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from faultline.telemetry.snapshot import store

    written: list[str] = []
    real = store._write_at

    def fail_on_third(directory: int, name: str, data: bytes) -> None:
        if len(written) == 2:
            raise OSError(28, "No space left on device")
        written.append(name)
        real(directory, name, data)

    monkeypatch.setattr(store, "_write_at", fail_on_third)
    with pytest.raises(OSError, match="No space"):
        _write(tmp_path, synthetic.contents())
    assert list(tmp_path.iterdir()) == []
    monkeypatch.setattr(store, "_write_at", real)
    _write(tmp_path, synthetic.contents())  # the retry is not blocked
    assert [p.name for p in tmp_path.iterdir()] == [synthetic.SNAPSHOT_ID]
