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


def test_mcnemar_known_values() -> None:
    from faultline.evals.stats import mcnemar_exact

    assert mcnemar_exact(0, 0) == 1.0
    assert mcnemar_exact(5, 5) == 1.0
    assert mcnemar_exact(10, 0) == pytest.approx(2 / 1024)  # 2 x 0.5^10
    assert mcnemar_exact(170, 0) < 1e-50
    assert mcnemar_exact(0, 2) == pytest.approx(0.5)


@given(st.integers(0, 200), st.integers(0, 200))
def test_mcnemar_is_symmetric_and_a_probability(a: int, b: int) -> None:
    from faultline.evals.stats import mcnemar_exact

    assert mcnemar_exact(a, b) == mcnemar_exact(b, a)
    assert 0.0 <= mcnemar_exact(a, b) <= 1.0


def test_holm_adjustment() -> None:
    from faultline.evals.stats import holm

    adjusted = holm({"a": 0.01, "b": 0.04, "c": 0.03})
    assert adjusted == pytest.approx({"a": 0.03, "c": 0.06, "b": 0.06})
    assert holm({}) == {}


def test_holm_with_ties_and_invalid_values() -> None:
    from faultline.evals.stats import holm

    assert holm({"a": 0.02, "b": 0.02}) == pytest.approx({"a": 0.04, "b": 0.04})
    with pytest.raises(ValueError, match="between 0 and 1"):
        holm({"a": 1.5})
