"""The snapshot exporter's guards and the snapshot writer's checks (M1 slice 7)."""

import hashlib
import itertools
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from faultline.domain.base import TimeWindow
from faultline.domain.errors import SnapshotError
from faultline.security.redaction import REDACTION_VERSION
from faultline.telemetry.metric_catalog import STEP, align
from faultline.telemetry.replay.backend import ReplayBackend
from faultline.telemetry.snapshot.exporter import (
    ExportOptions,
    check_trace_coverage,
    chunks,
    coverage,
    default_case,
    record_snapshot,
)
from faultline.telemetry.snapshot.format import MIN_HISTORY
from faultline.telemetry.snapshot.store import SnapshotContents, write_snapshot
from faultline.telemetry.types import ChangeEvent, SpanRecord
from tests.fixtures import synthetic_snapshot as synthetic
from tests.fixtures.fake_demo import FakeDemo

T0 = datetime(2026, 10, 11, 12, 0, 7, tzinfo=UTC)
END = T0 + timedelta(minutes=10)
NOW = END + timedelta(minutes=2)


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
    live = demo.live_backend()
    try:
        await record_snapshot(
            live,
            demo.alertmanager(),
            default_case("c1", T0, END, "3.1.0"),
            tmp_path,
            now=options.pop("now", NOW),  # type: ignore[arg-type]
            options=ExportOptions(**options),  # type: ignore[arg-type]
        )
    finally:
        await live.aclose()


async def test_an_incident_that_has_not_settled_is_refused(tmp_path: Path) -> None:
    with pytest.raises(SnapshotError, match="wait until the last points"):
        await _record(FakeDemo(), tmp_path, now=END + timedelta(seconds=10))
    assert not (tmp_path / "c1").exists()


async def test_a_history_off_the_grid_is_refused(tmp_path: Path) -> None:
    demo = FakeDemo()
    case = default_case("c1", T0, END, "3.1.0")
    off = case.model_copy(
        update={
            "windows": case.windows.model_copy(
                update={
                    "history": TimeWindow(
                        start=case.windows.history.start - timedelta(seconds=1),
                        end=case.windows.history.end,
                    )
                }
            )
        }
    )
    live = demo.live_backend()
    try:
        with pytest.raises(SnapshotError, match="catalog step"):
            await record_snapshot(live, demo.alertmanager(), off, tmp_path, now=NOW)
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


async def test_a_window_jaeger_holds_whole_is_recorded(tmp_path: Path) -> None:
    control_start = T0 - timedelta(minutes=32)
    spans = [_span(i, control_start + timedelta(seconds=10 * i)) for i in range(6 * 42)]
    await _record(FakeDemo.from_contents(spans=spans), tmp_path)
    replay = ReplayBackend.open(tmp_path, "c1")
    assert replay.snapshot.meta.redaction_version == REDACTION_VERSION
    found = await replay.find_spans(replay.snapshot.case.windows.event_window, limit=1000)
    assert len(found) == 6 * 42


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
    events = synthetic.WINDOWS.event_window
    inside = _span(1, events.start + timedelta(seconds=1))
    before = _span(2, events.start - timedelta(seconds=5)).model_copy(
        update={"trace_id": inside.trace_id}
    )
    _write(tmp_path, _contents(spans=[inside, before]))
    assert len(ReplayBackend.open(tmp_path, synthetic.SNAPSHOT_ID).snapshot.parquet) == 3


def test_a_trace_entirely_outside_the_event_window_is_refused(tmp_path: Path) -> None:
    outside = _span(1, synthetic.WINDOWS.event_window.start - timedelta(seconds=5))
    with pytest.raises(SnapshotError, match="no span inside the event window"):
        _write(tmp_path, _contents(spans=[outside]))


def test_changes_must_overlap_the_history_window(tmp_path: Path) -> None:
    history = synthetic.WINDOWS.history
    straddling = ChangeEvent(
        id="chg-straddle", kind="flag", target="f", service=None, description="d", author=None,
        ts_earliest=history.end - timedelta(seconds=5),
        ts_latest=history.end + timedelta(seconds=5),
        observed_at=history.end + timedelta(seconds=6),
    )  # fmt: skip
    _write(tmp_path / "a", _contents(changes=[straddling]))
    after = straddling.model_copy(update={"ts_earliest": history.end + timedelta(seconds=1)})
    with pytest.raises(SnapshotError, match="do not overlap"):
        _write(tmp_path / "b", _contents(changes=[after]))
