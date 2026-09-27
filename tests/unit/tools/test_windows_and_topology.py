"""Window clamping (security review of slice 1) and graph reachability."""

from datetime import UTC, datetime, timedelta

import pytest

from faultline.domain.base import TimeWindow
from faultline.domain.errors import ToolError
from faultline.telemetry.types import TopologyEdge
from faultline.tools.catalog.changes import when
from faultline.tools.catalog.topology import reach
from faultline.tools.windows import FUTURE_SKEW, clamp_window, cover

T = datetime(2026, 9, 27, 12, tzinfo=UTC)
H = timedelta(hours=1)
BOUNDS = TimeWindow(start=T - 2 * H, end=T)


def w(start: timedelta, end: timedelta) -> TimeWindow:
    return TimeWindow(start=T + start, end=T + end)


def test_inside_is_unchanged_and_overlap_is_cut() -> None:
    assert clamp_window(w(-H, -H / 2), BOUNDS, T, "window") == w(-H, -H / 2)
    assert clamp_window(w(-3 * H, -H), BOUNDS, T, "window") == w(-2 * H, -H)


def test_disjoint_and_future_windows_are_refused() -> None:
    with pytest.raises(ToolError, match="outside the investigation range"):
        clamp_window(w(-5 * H, -4 * H), BOUNDS, T, "window")
    with pytest.raises(ToolError, match="ends in the future"):
        clamp_window(w(-H, FUTURE_SKEW + timedelta(seconds=1)), BOUNDS, T, "baseline")
    assert clamp_window(w(-H, FUTURE_SKEW), BOUNDS, T + FUTURE_SKEW, "window").end == T


def test_cover() -> None:
    assert cover(w(-H, -H / 2), w(-2 * H, -1.5 * H)) == w(-2 * H, -H / 2)


EDGES = [
    TopologyEdge(caller="frontend", callee="checkout", calls=10),
    TopologyEdge(caller="checkout", callee="payment", calls=5),
    TopologyEdge(caller="checkout", callee="cart", calls=5),
    TopologyEdge(caller="loadgen", callee="frontend", calls=10),
]


def test_reach_both_ways_with_depth() -> None:
    assert reach(EDGES, "checkout", 1, forward=True) == {"cart": 1, "payment": 1}
    assert reach(EDGES, "payment", 1, forward=False) == {"checkout": 1}
    assert reach(EDGES, "payment", 3, forward=False) == {"checkout": 1, "frontend": 2, "loadgen": 3}
    assert reach(EDGES, "unknown", 3, forward=True) == {}


def test_change_times_are_intervals_unless_exact() -> None:
    assert when(T.isoformat(), T.isoformat()) == "at 2026-09-27T12:00:00Z"
    earlier = (T - timedelta(seconds=20)).isoformat()
    assert when(earlier, T.isoformat()) == (
        "between 2026-09-27T11:59:40Z and 2026-09-27T12:00:00Z (20 s)"
    )
