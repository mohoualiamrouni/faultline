"""Statistics for evaluation and measurement reports (EVALS section 4). Pure functions.

`wilson_interval` is for deterministic component measurements with one binary outcome per case
and no repetition (for example, whether redaction masked a planted secret): the Wilson score
interval keeps its coverage near the nominal level at small counts and at rates near 0 or 1,
where the normal approximation and a percentile bootstrap degenerate (0 of 25 would give
[0, 0]). Evaluation runs with repetitions use the cluster bootstrap of EVALS section 4 instead.
"""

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
