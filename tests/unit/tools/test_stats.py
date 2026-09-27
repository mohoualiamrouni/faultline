"""Robust statistics: known cases and invariance properties."""

import pytest
from hypothesis import assume, given
from hypothesis import strategies as st

from faultline.tools.stats import Z_CAP, baseline, change_point, robust_z

values = st.lists(
    st.floats(min_value=-1e6, max_value=1e6, allow_nan=False, allow_infinity=False),
    min_size=1,
    max_size=60,
)
shifts = st.floats(min_value=-1e3, max_value=1e3, allow_nan=False)
scales = st.floats(min_value=0.01, max_value=100.0)


def test_known_baseline_and_z() -> None:
    reference = baseline([1.0, 2.0, 3.0, 4.0, 100.0])
    assert reference.median == 3.0
    assert reference.mad == 1.0
    assert robust_z(3.0 + 1.4826, reference) == pytest.approx(1.0)


def test_flat_baseline_uses_the_floor_and_the_cap() -> None:
    flat = baseline([0.0] * 20)
    assert robust_z(0.0, flat) == 0.0
    assert robust_z(0.5, flat) == Z_CAP
    assert robust_z(-0.5, flat) == -Z_CAP


def test_baseline_needs_values() -> None:
    with pytest.raises(ValueError, match="at least one"):
        baseline([])


@given(values, st.floats(min_value=-1e6, max_value=1e6), shifts)
def test_z_is_shift_invariant(sample: list[float], point: float, shift: float) -> None:
    reference = baseline(sample)
    moved = baseline([value + shift for value in sample])
    assume(1.4826 * reference.mad > 0.01 * max(abs(reference.median), abs(moved.median)) + 1e-3)
    assert robust_z(point + shift, moved) == pytest.approx(robust_z(point, reference), abs=1e-6)


@given(values, st.floats(min_value=-1e6, max_value=1e6), scales)
def test_z_is_scale_invariant(sample: list[float], point: float, scale: float) -> None:
    reference = baseline(sample)
    assume(1.4826 * reference.mad > 0.01 * abs(reference.median) + 1e-3)
    scaled = baseline([value * scale for value in sample])
    assert robust_z(point * scale, scaled) == pytest.approx(robust_z(point, reference), rel=1e-6)


def test_change_point_finds_a_step() -> None:
    series = [1.0, 1.1, 0.9, 1.0] * 10 + [5.0, 5.1, 4.9, 5.0] * 5
    assert change_point(series) == 40


def test_no_change_point_in_noise_or_short_series() -> None:
    assert change_point([1.0, 1.02, 0.98, 1.01, 0.99, 1.0] * 10) is None
    assert change_point([1.0, 5.0, 5.0]) is None


def step_series(n: int, where: float) -> tuple[list[float], int]:
    split = max(2, min(n - 2, int(n * where)))
    series = [((i * 7919) % 13) / 100 for i in range(split)]
    series += [10 + ((i * 104729) % 13) / 100 for i in range(n - split)]
    return series, split


@given(st.integers(min_value=4, max_value=200), st.floats(min_value=0.2, max_value=0.8), scales)
def test_change_point_is_scale_invariant(n: int, where: float, scale: float) -> None:
    series, split = step_series(n, where)
    assert change_point(series) == split
    assert change_point([value * scale for value in series]) == split


@given(
    st.integers(min_value=4, max_value=200),
    st.floats(min_value=0.2, max_value=0.8),
    st.floats(min_value=-100, max_value=100),
)
def test_change_point_is_shift_invariant(n: int, where: float, shift: float) -> None:
    # Within the range where the MAD, not the 1 percent floor, sets the scale: a 10-unit step on a
    # level of 100 is still 10 percent. A larger level turns small steps into noise on purpose.
    series, split = step_series(n, where)
    assert change_point([value + shift for value in series]) == split
