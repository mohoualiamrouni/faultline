"""Robust statistics for digests: median, MAD, robust z-score, change point. All pure.

Robust z (median and MAD, scaled by 1.4826 so it matches a standard deviation on normal data) is
the anomaly score before the ML layer (SPEC 6.4.1, M6). A flat baseline has a MAD of 0; the scale
then has a floor, 1 percent of the baseline median or `SCALE_FLOOR`, and scores are capped at
`Z_CAP`, so a jump from a constant 0 reads as "at least 1000" rather than infinity.

The change point is the split of a series into two sides that minimizes the summed absolute
deviations of each side from its own median (a robust, L1 version of the least-squares split). A
first version maximized the weighted distance between the two medians; that favors splits too early,
because a side's median only moves once more than half of it is past the change (caught on the
synthetic fixture, where it put a 12:00 fault at 11:51). The search tries at most `MAX_CANDIDATES`
evenly spaced splits, then every split around the best one, which bounds the cost on a 24-hour
window (5,760 points at 15 s). A split is reported only when the right side's median differs from
the left side's by at least `SHIFT_THRESHOLD` robust scales; otherwise the series has no change
point and noise is not reported as one.

Cost is bounded whatever the input (security review of slice 3, finding 3): a series longer than
`MAX_POINTS` is decimated to at most that many points and the index mapped back, so the resolution
of the change point is then `ceil(n / MAX_POINTS)` points (one minute for 24 hours at 15 s), and a
series holding a non-finite or extreme value (beyond `EXTREME`) has no change point.
"""

import math
import statistics
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

MAD_TO_SIGMA: Final = 1.4826
SCALE_FLOOR: Final = 1e-6
Z_CAP: Final = 1000.0
MAX_CANDIDATES: Final = 64
MIN_SIDE: Final = 2
SHIFT_THRESHOLD: Final = 3.0
MAX_POINTS: Final = 1500  # longer series are decimated first (security review of slice 3)
EXTREME: Final = 1e150  # beyond this, sums of deviations can overflow to infinity


@dataclass(frozen=True)
class Baseline:
    median: float
    mad: float
    n: int

    @property
    def scale(self) -> float:
        return max(MAD_TO_SIGMA * self.mad, 0.01 * abs(self.median), SCALE_FLOOR)


def baseline(values: Sequence[float]) -> Baseline:
    if not values:
        raise ValueError("a baseline needs at least one value")
    center = statistics.median(values)
    return Baseline(center, statistics.median(abs(value - center) for value in values), len(values))


def robust_z(value: float, reference: Baseline) -> float:
    z = (value - reference.median) / reference.scale
    return max(-Z_CAP, min(Z_CAP, z))


def change_point(values: Sequence[float]) -> int | None:
    """Index of the first point after the shift, or None when there is no clear shift."""
    if any(not math.isfinite(value) or abs(value) > EXTREME for value in values):
        return None
    if len(values) > MAX_POINTS:
        factor = math.ceil(len(values) / MAX_POINTS)
        found = _change_point(values[::factor])
        return None if found is None else found * factor
    return _change_point(values)


def _change_point(values: Sequence[float]) -> int | None:
    n = len(values)
    if n < 2 * MIN_SIDE:
        return None
    candidates = range(MIN_SIDE, n - MIN_SIDE + 1)
    stride = max(1, math.ceil(len(candidates) / MAX_CANDIDATES))
    coarse = min(candidates[::stride], key=lambda split: (_split_cost(values, split), split))
    around = range(max(MIN_SIDE, coarse - stride + 1), min(n - MIN_SIDE, coarse + stride - 1) + 1)
    best = min(around, key=lambda split: (_split_cost(values, split), split))
    left = baseline(values[:best])
    if abs(statistics.median(values[best:]) - left.median) < SHIFT_THRESHOLD * left.scale:
        return None
    return best


def _split_cost(values: Sequence[float], split: int) -> float:
    return _l1(values[:split]) + _l1(values[split:])


def _l1(values: Sequence[float]) -> float:
    center = statistics.median(values)
    return sum(abs(value - center) for value in values)
