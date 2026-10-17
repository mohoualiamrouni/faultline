"""Replay backend over the synthetic snapshot."""

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest

from faultline.domain.base import TimeWindow
from faultline.domain.errors import SnapshotCatalogMismatch, SnapshotError, WindowOutsideSnapshot
from faultline.telemetry.backend import TelemetryBackend
from faultline.telemetry.reference import reference_window
from faultline.telemetry.replay.backend import ReplayBackend
from faultline.telemetry.snapshot.store import load_snapshot
from tests.fixtures import synthetic_snapshot as fixture

T0 = fixture.T0
MIN = timedelta(minutes=1)


def window(start: timedelta, end: timedelta) -> TimeWindow:
    return TimeWindow(start=T0 + start, end=T0 + end)


@pytest.fixture
def backend() -> Iterator[ReplayBackend]:
    opened = ReplayBackend.open(fixture.SNAPSHOTS_DIR, fixture.SNAPSHOT_ID)
    yield opened
    opened.close()


def test_implements_the_protocol(backend: ReplayBackend) -> None:
    typed: TelemetryBackend = backend
    assert typed.mode == "replay"
    assert typed.snapshot_id == fixture.SNAPSHOT_ID


async def test_series_on_the_grid_for_one_service(backend: ReplayBackend) -> None:
    [series] = await backend.query_series("error_ratio", window(-1 * MIN, 1 * MIN), "payment")
    assert series.service == "payment"
    times = [point.ts for point in series.points]
    assert times[0] == T0 - MIN
    assert times[-1] == T0 + MIN
    assert len(times) == 9  # 2 minutes at 15 s, both ends included
    before = [p.value for p in series.points if p.ts < T0]
    after = [p.value for p in series.points if p.ts >= T0]
    assert max(before) < 0.01 < 0.4 < min(after)


async def test_series_window_is_aligned_to_the_step(backend: ReplayBackend) -> None:
    exact = await backend.query_series("rps", window(-1 * MIN, 0 * MIN), "cart")
    shifted = await backend.query_series(
        "rps", window(-1 * MIN + timedelta(seconds=7), -timedelta(seconds=3)), "cart"
    )
    assert shifted == exact


async def test_all_services_ordered(backend: ReplayBackend) -> None:
    series = await backend.query_series("rps", window(-1 * MIN, 0 * MIN))
    assert [entry.service for entry in series] == sorted(fixture.SERVICES)


async def test_history_reaches_two_hours_back(backend: ReplayBackend) -> None:
    [series] = await backend.query_series("rps", window(-120 * MIN, -119 * MIN), "cart")
    assert series.points[0].ts == T0 - 120 * MIN


async def test_windows_outside_the_snapshot_are_refused(backend: ReplayBackend) -> None:
    # The extents come from the alert at T0 + 2 min (ADR 0010): series from T0 - 2 h 13 min,
    # events from T0 - 45 min, both up to T0 + 7 min.
    with pytest.raises(WindowOutsideSnapshot, match="history"):
        await backend.query_series("rps", window(-140 * MIN, 0 * MIN), "cart")
    with pytest.raises(WindowOutsideSnapshot, match="event"):
        await backend.find_spans(window(-50 * MIN, 0 * MIN), limit=10)
    with pytest.raises(WindowOutsideSnapshot):
        await backend.search_logs(window(0 * MIN, 8 * MIN), limit=10)


async def test_spans_filtered_ordered_and_limited(backend: ReplayBackend) -> None:
    errors = await backend.find_spans(window(0 * MIN, 5 * MIN), errors_only=True, limit=500)
    assert errors
    assert all(span.status_code == "error" for span in errors)
    assert errors == sorted(errors, key=lambda s: (s.start_ts, s.trace_id, s.span_id))
    before = await backend.find_spans(window(-30 * MIN, -1 * MIN), errors_only=True, limit=500)
    assert before == []
    payment = await backend.find_spans(window(0 * MIN, 5 * MIN), service="payment", limit=3)
    assert len(payment) == 3
    assert {span.service for span in payment} == {"payment"}


async def test_get_trace_returns_the_whole_trace(backend: ReplayBackend) -> None:
    [first, *_] = await backend.find_spans(window(0 * MIN, 1 * MIN), errors_only=True, limit=1)
    trace = await backend.get_trace(first.trace_id)
    assert [span.service for span in trace] == ["frontend", "checkout", "payment"]
    assert await backend.get_trace("0" * 32) == []


async def test_logs_by_severity_and_text(backend: ReplayBackend) -> None:
    events = window(-45 * MIN, 7 * MIN)
    page = await backend.search_logs(events, min_severity="error", limit=50)
    assert page.complete
    errors = page.records
    assert len(errors) == 21  # one every 20 s from T0 + 5 s, up to T0 + 7 min
    assert {log.service for log in errors} == {"payment"}
    found = (
        await backend.search_logs(events, service="payment", text="PROCESSOR", limit=5)
    ).records
    assert len(found) == 5
    assert all("processor" in log.body for log in found)
    # `%` and `_` are plain characters, not LIKE wildcards.
    assert (await backend.search_logs(events, text="%", limit=5)).records == ()
    assert (await backend.search_logs(events, text="order_placed", limit=5)).records == ()


async def test_changes_overlap_and_service(backend: ReplayBackend) -> None:
    around_t0 = await backend.list_changes(window(-1 * MIN, 1 * MIN))
    assert [change.id for change in around_t0] == ["chg-flag-0001"]
    # The flag change is known only within 20 s before T0: a window ending 10 s before T0
    # still overlaps it.
    early = await backend.list_changes(window(-1 * MIN, -timedelta(seconds=10)))
    assert [change.id for change in early] == ["chg-flag-0001"]
    decoy = await backend.list_changes(window(-10 * MIN, -5 * MIN), service="cart")
    assert [change.id for change in decoy] == ["chg-config-0002"]
    assert await backend.list_changes(window(-10 * MIN, -5 * MIN), service="payment") == []


async def test_topology_and_status(backend: ReplayBackend) -> None:
    edges = await backend.topology(reference_window(fixture.ALERT_STARTS_AT))
    assert [(e.caller, e.callee) for e in edges] == sorted((c, d) for c, d, _ in fixture.EDGES)
    status = await backend.upstream_status(
        "stripe", "https://status.example.com/api/v2/summary.json"
    )
    assert status.indicator == "unknown"
    assert status.incidents == ()


def test_a_snapshot_from_another_catalog_is_refused() -> None:
    snapshot = load_snapshot(fixture.SNAPSHOTS_DIR, fixture.SNAPSHOT_ID).data
    with pytest.raises(SnapshotCatalogMismatch, match="re-record"):
        ReplayBackend(snapshot, catalog_sha="0" * 64)


def test_a_tampered_snapshot_is_refused(tmp_path: Path) -> None:
    fixture.write(tmp_path)
    metrics = tmp_path / fixture.SNAPSHOT_ID / "metrics.parquet"
    metrics.write_bytes(metrics.read_bytes()[:-1] + b"\0")
    with pytest.raises(SnapshotError, match="manifest"):
        ReplayBackend.open(tmp_path, fixture.SNAPSHOT_ID)


async def test_only_the_fixed_statements_run(backend: ReplayBackend) -> None:
    with pytest.raises(ValueError, match="fixed statements"):
        await backend._query("SELECT * FROM read_csv('/etc/hostname')", {})


async def test_topology_of_another_window_is_refused(backend: ReplayBackend) -> None:
    """A snapshot records the service graph of its alert's reference window only (ADR 0010);
    the case's control window, which no agent may know, is refused like any other."""
    for window in (fixture.WINDOWS.incident, fixture.WINDOWS.control):
        with pytest.raises(WindowOutsideSnapshot, match="reference window only"):
            await backend.topology(window)
