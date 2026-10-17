"""Call windows bounded to the investigation (security review of slice 1, constraint on slice 3).

A model writes the windows of a call. Before any backend sees them, every window is cut to the
range its handler declares (the investigation's range, or the events' range for traces and logs,
ADR 0010), and a window that ends in the future (beyond `FUTURE_SKEW` of clock skew) or does not
overlap the range at all is refused with `ToolError`. The clamped call is what runs
and what the evidence records, so replay reproduces it. Pure.
"""

from datetime import datetime, timedelta
from typing import Final

from faultline.domain.base import TimeWindow
from faultline.domain.calls import AnyToolCall
from faultline.domain.errors import ToolError
from faultline.tools import digests

FUTURE_SKEW: Final = timedelta(seconds=60)
RANGE_NAME: Final = "the investigation range"


def clamp_call(
    call: AnyToolCall, bounds: TimeWindow, now: datetime, range_name: str = RANGE_NAME
) -> AnyToolCall:
    updates: dict[str, TimeWindow] = {}
    for name, value in vars(call).items():
        if isinstance(value, TimeWindow):
            updates[name] = clamp_window(value, bounds, now, name, range_name)
    return call.model_copy(update=updates) if updates else call


def clamp_window(
    window: TimeWindow,
    bounds: TimeWindow,
    now: datetime,
    name: str,
    range_name: str = RANGE_NAME,
) -> TimeWindow:
    if window.end > now + FUTURE_SKEW:
        raise ToolError(f"{name} ends in the future ({digests.ts(window.end)})")
    start, end = max(window.start, bounds.start), min(window.end, bounds.end)
    if start > end:
        raise ToolError(
            f"{name} {digests.window(window)} is outside {range_name} {digests.window(bounds)}"
        )
    return TimeWindow(start=start, end=end)


def cover(*windows: TimeWindow) -> TimeWindow:
    """The smallest window containing all of them."""
    return TimeWindow(
        start=min(window.start for window in windows), end=max(window.end for window in windows)
    )
