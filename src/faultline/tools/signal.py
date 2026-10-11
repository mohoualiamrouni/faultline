"""Is an injected fault visible in a digest? The prototype of M2's observability gate (M1 slice 7,
owner's request of 2026-10-11): parity proves nothing if the fault does not show.

Rule, fixed before the acceptance run and not tuned on it: the fault is visible when, for at
least one of the named services, `metrics.compare` of `error_ratio` over the incident window
against the control window gives both
- a median increase (`delta`) of at least `MIN_ERROR_RATIO_DELTA`, 0.05 (5 points), and
- a robust z of at least `MIN_ROBUST_Z`, 3.
Why these numbers: `paymentFailure` at 50% fails about half of the charges, so the error ratio of
`payment` and of `checkout` (which calls it on every order) should rise by tens of points. Fault
free, one hour on 2026-10-11 (15:40 to 16:40 UTC, 241 points per service at the catalog step):
`payment` and `checkout` stayed at 0, and the highest value of any service was 1.45%
(`frontend-proxy`). 5 points is more than three times that maximum and a tenth of the expected
effect; z of 3 is the usual "clearly outside the baseline" bar.

The z here is the rule's own, not the digest's `robust_z`: delta over max(1.4826 x MAD of the
control window, `MIN_SCALE`). The digest's scale has a generic floor of 1e-6 and its z is capped
at 1000, so on a flat control window (the normal case for `payment` and `checkout`: median 0,
MAD 0) any rise gives z = 1000 and the z bar would decide nothing (`eval-auditor`, 2026-10-11).
`MIN_SCALE` is 0.01, one point of error ratio, fixed with the rest before the run: on a flat
window z >= 3 means a rise of at least 3 points, so the 5 point bar still decides there, and the
z bar decides when the control window is noisy. A missing median or MAD counts as not visible.
This is M1's acceptance check only, not M2's observability gate (owner, 2026-10-11). Pure.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final

from pydantic import JsonValue

MIN_ERROR_RATIO_DELTA: Final = 0.05
MIN_ROBUST_Z: Final = 3.0
MIN_SCALE: Final = 0.01  # one point of error ratio
MAD_TO_SIGMA: Final = 1.4826


@dataclass(frozen=True)
class ServiceSignal:
    service: str
    delta: float | None
    robust_z: float | None

    @property
    def visible(self) -> bool:
        return (
            self.delta is not None
            and self.robust_z is not None
            and self.delta >= MIN_ERROR_RATIO_DELTA
            and self.robust_z >= MIN_ROBUST_Z
        )


def _number(value: JsonValue) -> float | None:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def floored_z(delta: float | None, baseline_mad: float | None) -> float | None:
    """The rule's z: `delta / max(1.4826 x MAD, MIN_SCALE)`. Pure."""
    if delta is None or baseline_mad is None:
        return None
    return delta / max(MAD_TO_SIGMA * baseline_mad, MIN_SCALE)


def error_ratio_signals(results: Mapping[str, Mapping[str, JsonValue]]) -> list[ServiceSignal]:
    """One verdict per service, from `metrics.compare` full results of `error_ratio` keyed by
    service. Pure."""
    signals = []
    for service, result in sorted(results.items()):
        if result.get("metric") != "error_ratio":
            raise ValueError("the signal rule reads metrics.compare results of error_ratio")
        baseline = result.get("baseline")
        mad = _number(baseline.get("mad")) if isinstance(baseline, Mapping) else None
        delta = _number(result.get("delta"))
        signals.append(ServiceSignal(service=service, delta=delta, robust_z=floored_z(delta, mad)))
    return signals


def fault_visible(signals: list[ServiceSignal]) -> bool:
    """True when at least one service shows the fault. Pure."""
    return any(signal.visible for signal in signals)
