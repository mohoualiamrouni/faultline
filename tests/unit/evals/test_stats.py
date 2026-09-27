"""Wilson score interval: known values and properties."""

import pytest
from hypothesis import given
from hypothesis import strategies as st

from faultline.evals.stats import wilson_interval


@pytest.mark.parametrize(
    ("k", "n", "low", "high"),
    [
        (1, 26, 0.0068, 0.1889),  # the owner's slice 4 review: 0.7 % to 18.9 %
        (0, 25, 0.0, 0.1332),
        (50, 100, 0.4038, 0.5962),
        (100, 100, 0.9630, 1.0),
    ],
)
def test_known_values(k: int, n: int, low: float, high: float) -> None:
    lo, hi = wilson_interval(k, n)
    assert lo == pytest.approx(low, abs=1e-4)
    assert hi == pytest.approx(high, abs=1e-4)


@given(st.integers(1, 5000).flatmap(lambda n: st.tuples(st.integers(0, n), st.just(n))))
def test_interval_is_inside_0_1_and_contains_the_estimate(case: tuple[int, int]) -> None:
    k, n = case
    lo, hi = wilson_interval(k, n)
    assert 0.0 <= lo <= k / n <= hi <= 1.0


@given(st.integers(1, 2000).flatmap(lambda n: st.tuples(st.integers(0, n), st.just(n))))
def test_interval_is_symmetric_under_complement(case: tuple[int, int]) -> None:
    k, n = case
    lo, hi = wilson_interval(k, n)
    clo, chi = wilson_interval(n - k, n)
    assert lo == pytest.approx(1 - chi, abs=1e-12)
    assert hi == pytest.approx(1 - clo, abs=1e-12)


def test_more_trials_give_a_narrower_interval() -> None:
    lo_small, hi_small = wilson_interval(1, 26)
    lo_big, hi_big = wilson_interval(10, 260)
    assert hi_big - lo_big < hi_small - lo_small


@pytest.mark.parametrize(("k", "n", "c"), [(0, 0, 0.95), (3, 2, 0.95), (-1, 5, 0.95), (1, 5, 1.0)])
def test_invalid_arguments(k: int, n: int, c: float) -> None:
    with pytest.raises(ValueError, match="must"):
        wilson_interval(k, n, c)
