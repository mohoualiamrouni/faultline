"""Wilson score interval: known values and properties; power of the exact McNemar test."""

import random

import pytest
from hypothesis import given
from hypothesis import strategies as st

from faultline.evals import stats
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


# Power of the exact McNemar test (M2 sizing, owner's figures of 2026-10-11) -----------------


@pytest.mark.parametrize(("cases", "expected"), [(40, 0.271), (120, 0.769), (150, 0.864)])
def test_power_matches_the_owners_figures(cases: int, expected: float) -> None:
    """Alpha 0.05, 35% discordant pairs, +15 points: 27%, 77% and 86%, the owner's figures of
    2026-10-11 (their source tool is not recorded; the simulation below is the independent
    check)."""
    assert stats.mcnemar_power(cases, 0.35, 0.15) == pytest.approx(expected, abs=0.0015)


@pytest.mark.parametrize(("cases", "runs"), [(40, 4000), (120, 3000)])
def test_power_matches_a_simulation(cases: int, runs: int) -> None:
    """An independent check: a raw random generator and `mcnemar_exact`, sharing neither the
    critical values nor the binomial code of `mcnemar_power`."""
    rng = random.Random(20261011 + cases)  # noqa: S311 (a seeded simulation, not a secret)
    rate, difference = 0.35, 0.15
    favour = (rate + difference) / (2 * rate)
    rejected = 0
    for _ in range(runs):
        better = worse = 0
        for _ in range(cases):
            if rng.random() < rate:
                if rng.random() < favour:
                    better += 1
                else:
                    worse += 1
        rejected += stats.mcnemar_exact(worse, better) <= 0.05
    simulated = rejected / runs
    error = (simulated * (1 - simulated) / runs) ** 0.5
    assert abs(simulated - stats.mcnemar_power(cases, rate, difference)) < 4 * error


@pytest.mark.parametrize("cases", [0, 5, 10, 40, 120])
def test_without_a_difference_power_is_at_most_alpha(cases: int) -> None:
    """The exact test is conservative: its size never exceeds alpha."""
    assert stats.mcnemar_power(cases, 0.35, 0.0) <= 0.05


def test_power_grows_with_the_difference() -> None:
    powers = [stats.mcnemar_power(80, 0.35, d) for d in (0.0, 0.05, 0.10, 0.15, 0.25, 0.35)]
    assert powers == sorted(powers)
    assert powers[-1] > 0.99


def test_cases_for_power_is_where_power_stays_above_the_target() -> None:
    cases = stats.cases_for_power(0.5, 0.35, 0.25, limit=120)
    assert stats.mcnemar_power(cases, 0.35, 0.25) >= 0.5
    assert stats.mcnemar_power(cases - 1, 0.35, 0.25) < 0.5
    assert all(stats.mcnemar_power(n, 0.35, 0.25) >= 0.5 for n in range(cases, 121))


@pytest.mark.parametrize(
    "arguments",
    [(-1, 0.35, 0.1), (10, 0.0, 0.0), (10, 1.5, 0.1), (10, 0.35, 0.4), (10, 0.35, -0.1),
     (10, 0.35, 0.1, 0.0)],
)  # fmt: skip
def test_power_refuses_impossible_arguments(arguments: tuple[float, ...]) -> None:
    with pytest.raises(ValueError, match="must"):
        stats.mcnemar_power(*arguments)  # type: ignore[arg-type]


def test_cases_for_power_refuses_an_unreachable_target() -> None:
    with pytest.raises(ValueError, match=r"below 0\.9"):
        stats.cases_for_power(0.9, 0.35, 0.15, limit=50)


# Clustering by scenario (owner, 2026-10-11): design effect 1 + (m - 1) x ICC -------------------


def test_design_effect() -> None:
    assert stats.design_effect(1, 0.3) == 1.0
    assert stats.design_effect(3, 0.3) == pytest.approx(1.6)
    assert stats.design_effect(5, 0.0) == 1.0
    assert stats.effective_cases(207, 3, 0.3) == 129
    with pytest.raises(ValueError, match="at least 1"):
        stats.design_effect(0.5, 0.3)
    with pytest.raises(ValueError, match="between 0 and 1"):
        stats.design_effect(3, 1.2)


def test_clustering_costs_power() -> None:
    independent = stats.mcnemar_power(150, 0.35, 0.15)
    clustered = stats.clustered_mcnemar_power(150, 3, 0.3, 0.35, 0.15)
    assert clustered < independent
    assert clustered == stats.mcnemar_power(93, 0.35, 0.15)  # 150 / 1.6, rounded down


@pytest.mark.parametrize(("m", "scenarios", "cases"), [(1, 129, 129), (2, 84, 168), (3, 69, 207)])
def test_scenarios_for_power(m: int, scenarios: int, cases: int) -> None:
    """Alpha 0.05, 35% discordant pairs, +15 points, ICC 0.3, 80% power (M1 plan, M2 sizing)."""
    assert stats.scenarios_for_power(0.8, m, 0.3, 0.35, 0.15) == (scenarios, cases)
    assert stats.effective_cases(cases, m, 0.3) >= stats.cases_for_power(0.8, 0.35, 0.15)
