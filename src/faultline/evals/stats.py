"""Statistics for evaluation and measurement reports (EVALS section 4). Pure functions.

`wilson_interval` is for deterministic component measurements with one binary outcome per case
and no repetition (for example, whether redaction masked a planted secret): the Wilson score
interval keeps its coverage near the nominal level at small counts and at rates near 0 or 1,
where the normal approximation and a percentile bootstrap degenerate (0 of 25 would give
[0, 0]). Evaluation runs with repetitions use the cluster bootstrap of EVALS section 4 instead.
"""

import math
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
