"""Statistics for evaluation and measurement reports (EVALS section 4). Pure functions.

`wilson_interval` is for deterministic component measurements with one binary outcome per case
and no repetition (for example, whether redaction masked a planted secret): the Wilson score
interval keeps its coverage near the nominal level at small counts and at rates near 0 or 1,
where the normal approximation and a percentile bootstrap degenerate (0 of 25 would give
[0, 0]). Evaluation runs with repetitions use the cluster bootstrap of EVALS section 4 instead.
"""

import functools
import math
from fractions import Fraction
from statistics import NormalDist


def wilson_interval(successes: int, trials: int, confidence: float = 0.95) -> tuple[float, float]:
    """Two-sided Wilson score interval for a binomial proportion.

    Raises `ValueError` for `trials <= 0`, `successes` outside [0, trials] or `confidence`
    outside (0, 1)."""
    if trials <= 0:
        raise ValueError("trials must be positive")
    if not 0 <= successes <= trials:
        raise ValueError("successes must lie between 0 and trials")
    if not 0.0 < confidence < 1.0:
        raise ValueError("confidence must lie strictly between 0 and 1")
    z = NormalDist().inv_cdf(0.5 + confidence / 2)
    p = successes / trials
    denominator = 1 + z * z / trials
    center = (p + z * z / (2 * trials)) / denominator
    half = z * math.sqrt(p * (1 - p) / trials + z * z / (4 * trials * trials)) / denominator
    low = 0.0 if successes == 0 else max(0.0, center - half)
    high = 1.0 if successes == trials else min(1.0, center + half)  # exact at the ends
    return low, high


def mcnemar_exact(only_first: int, only_second: int) -> float:
    """Two-sided exact McNemar p-value for paired binary outcomes (EVALS section 4).

    `only_first` counts the cases where the first system failed and the second did not,
    `only_second` the reverse; cases where both agree carry no information. Under the null
    hypothesis each discordant case is a fair coin, so the p-value is a two-sided binomial test
    with p = 0.5 on the discordant cases. Computed exactly; beyond about 1,070 discordant cases a
    p-value below the smallest float is returned as 0.0."""
    if only_first < 0 or only_second < 0:
        raise ValueError("counts must be non-negative")
    discordant = only_first + only_second
    if discordant == 0:
        return 1.0
    smaller = min(only_first, only_second)
    tail = Fraction(sum(math.comb(discordant, k) for k in range(smaller + 1)), 1 << discordant)
    return float(min(Fraction(1), 2 * tail))  # exact until the final conversion


def holm(p_values: dict[str, float]) -> dict[str, float]:
    """Holm step-down adjusted p-values, for a family of tests (EVALS section 4). Pure."""
    if any(not 0.0 <= value <= 1.0 for value in p_values.values()):
        raise ValueError("p-values must lie between 0 and 1")
    ordered = sorted(p_values.items(), key=lambda item: item[1])
    count = len(ordered)
    adjusted: dict[str, float] = {}
    running = 0.0
    for rank, (name, value) in enumerate(ordered):
        running = max(running, min(1.0, (count - rank) * value))
        adjusted[name] = running
    return adjusted


@functools.lru_cache(maxsize=4096)
def _mcnemar_critical(discordant: int, alpha: float) -> int:
    """The largest `c` such that `mcnemar_exact(c, discordant - c) <= alpha`, or -1 when no split
    of `discordant` cases is significant. Exact (integer arithmetic). Pure."""
    total = 1 << discordant
    tail = 0
    critical = -1
    for k in range(discordant // 2 + 1):
        tail += math.comb(discordant, k)
        if 2 * Fraction(tail, total) > alpha:
            break
        critical = k
    return critical


def _binomial_pmf(trials: int, successes: int, p: float) -> float:
    """Binomial probability, computed in log space so large `trials` do not overflow. Pure."""
    if p in (0.0, 1.0):
        return float(successes == (trials if p == 1.0 else 0))
    log = (
        math.lgamma(trials + 1)
        - math.lgamma(successes + 1)
        - math.lgamma(trials - successes + 1)
        + successes * math.log(p)
        + (trials - successes) * math.log1p(-p)
    )
    return math.exp(log)


def mcnemar_power(
    cases: int, discordant_rate: float, difference: float, alpha: float = 0.05
) -> float:
    """Power of the two-sided exact McNemar test (`mcnemar_exact`) on `cases` paired cases. Pure.

    The model: each case is discordant with probability `discordant_rate`; a discordant case
    favours the better system with probability `(discordant_rate + difference) / (2 *
    discordant_rate)`, so the two systems' success rates differ by `difference`. The power sums,
    over every number of discordant cases, the binomial probability of that number times the
    probability that the split falls in the exact test's rejection region at `alpha` (either
    tail). The exact test is discrete, so power is not monotone in `cases`: it dips just after the
    rejection region gains a point (a sawtooth)."""
    if cases < 0:
        raise ValueError("cases must be non-negative")
    if not 0.0 < discordant_rate <= 1.0:
        raise ValueError("discordant_rate must lie in (0, 1]")
    if not 0.0 <= difference <= discordant_rate:
        raise ValueError("difference must lie between 0 and discordant_rate")
    if not 0.0 < alpha < 1.0:
        raise ValueError("alpha must lie strictly between 0 and 1")
    favour = (discordant_rate + difference) / (2 * discordant_rate)
    power = 0.0
    for discordant in range(cases + 1):
        reject = _rejection(discordant, alpha, favour)
        if reject:
            power += _binomial_pmf(cases, discordant, discordant_rate) * reject
    return min(1.0, power)


@functools.lru_cache(maxsize=65536)
def _rejection(discordant: int, alpha: float, favour: float) -> float:
    """The probability that `discordant` cases split into the rejection region at `alpha`,
    either tail. Cached: `cases_for_power` asks for the same values at every case count (the
    two tails never overlap, since the region stops before half). Pure."""
    critical = _mcnemar_critical(discordant, alpha)
    return min(
        1.0,
        sum(
            _binomial_pmf(discordant, k, favour) + _binomial_pmf(discordant, k, 1 - favour)
            for k in range(critical + 1)
        ),
    )


def cases_for_power(
    target: float,
    discordant_rate: float,
    difference: float,
    alpha: float = 0.05,
    limit: int = 600,
) -> int:
    """The smallest number of cases from which `mcnemar_power` stays at or above `target` up to
    `limit` (because of the sawtooth, the first number that reaches it can dip again). Raises
    `ValueError` when power is still below `target` at `limit`. Pure."""
    if not 0.0 < target < 1.0:
        raise ValueError("target must lie strictly between 0 and 1")
    steady: int | None = None
    for cases in range(limit + 1):
        if mcnemar_power(cases, discordant_rate, difference, alpha) >= target:
            steady = cases if steady is None else steady
        else:
            steady = None
    if steady is None:
        raise ValueError(f"power is below {target} at {limit} cases")
    return steady


def design_effect(cases_per_scenario: float, icc: float) -> float:
    """Kish's design effect for cases grouped by scenario: `1 + (m - 1) x ICC`, with `m` cases per
    scenario and ICC the intraclass correlation of per-case outcomes within a scenario (EVALS
    section 4: cases of one scenario are not independent). Pure."""
    if cases_per_scenario < 1:
        raise ValueError("cases_per_scenario must be at least 1")
    if not 0.0 <= icc <= 1.0:
        raise ValueError("icc must lie between 0 and 1")
    return 1.0 + (cases_per_scenario - 1.0) * icc


def effective_cases(cases: int, cases_per_scenario: float, icc: float) -> int:
    """The number of independent cases `cases` grouped ones are worth, rounded down. Pure."""
    if cases < 0:
        raise ValueError("cases must be non-negative")
    return math.floor(cases / design_effect(cases_per_scenario, icc))


def clustered_mcnemar_power(
    cases: int,
    cases_per_scenario: float,
    icc: float,
    discordant_rate: float,
    difference: float,
    alpha: float = 0.05,
) -> float:
    """`mcnemar_power` at the effective number of cases (an approximation: the design effect
    deflates the sample, the exact test then runs as if on independent cases). Pure."""
    return mcnemar_power(
        effective_cases(cases, cases_per_scenario, icc), discordant_rate, difference, alpha
    )


def scenarios_for_power(
    target: float,
    cases_per_scenario: int,
    icc: float,
    discordant_rate: float,
    difference: float,
    alpha: float = 0.05,
    limit: int = 600,
) -> tuple[int, int]:
    """The distinct scenarios and the cases (`cases_per_scenario` each) needed for `target` power
    once clustering is counted: (scenarios, cases). Pure."""
    independent = cases_for_power(target, discordant_rate, difference, alpha, limit)
    deff = design_effect(cases_per_scenario, icc)
    scenarios = math.ceil(independent * deff / cases_per_scenario)
    while effective_cases(scenarios * cases_per_scenario, cases_per_scenario, icc) < independent:
        scenarios += 1  # the floor in `effective_cases` can need one more scenario
    return scenarios, scenarios * cases_per_scenario
