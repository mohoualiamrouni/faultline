"""The fault-visibility rule (prototype of M2's observability gate), on the synthetic snapshot:
`paymentFailure` at T0 shows; two fault-free windows do not."""

import json

import pytest

from faultline.tools import signal
from faultline.tools.catalog import default_registry
from faultline.tools.evidence import InMemoryEvidenceSink
from faultline.tools.signal import ServiceSignal, error_ratio_signals, fault_visible
from tests.unit.tools.conftest import call, make_context, window


async def _compare(
    backend: object, service: str, now: dict[str, str], before: dict[str, str]
) -> dict[str, object]:
    sink = InMemoryEvidenceSink()
    result = await default_registry().call(
        make_context(backend, sink),
        call({"tool": "metrics.compare", "service": service, "metric": "error_ratio",
              "window": now, "baseline": before}),
    )  # fmt: skip
    row = next(row for row in sink.rows if row.id == result.evidence_id)
    return json.loads(await sink.full_result(row.full_result_ref))  # type: ignore[no-any-return]


async def test_payment_failure_is_visible(backend: object) -> None:
    results = {
        service: await _compare(backend, service, window(0, 10), window(-32, -12))
        for service in ("payment", "checkout")
    }
    signals = error_ratio_signals(results)  # type: ignore[arg-type]
    assert fault_visible(signals), signals


async def test_a_fault_free_window_is_not(backend: object) -> None:
    results = {
        service: await _compare(backend, service, window(-22, -12), window(-32, -22))
        for service in ("payment", "checkout")
    }
    assert not fault_visible(error_ratio_signals(results))  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("delta", "z", "visible"),
    [(0.05, 3.0, True), (0.049, 50.0, False), (0.5, 2.9, False), (None, 9.0, False),
     (0.5, None, False)],
)  # fmt: skip
def test_both_bars_must_be_met(delta: float | None, z: float | None, visible: bool) -> None:
    assert ServiceSignal("payment", delta, z).visible is visible
    assert signal.MIN_ERROR_RATIO_DELTA == 0.05
    assert signal.MIN_ROBUST_Z == 3.0


def test_only_error_ratio_results_are_read() -> None:
    with pytest.raises(ValueError, match="error_ratio"):
        error_ratio_signals({"payment": {"metric": "rps", "delta": 1.0, "robust_z": 9.0}})


def _result(delta: float | None, mad: float | None) -> dict[str, object]:
    return {"metric": "error_ratio", "delta": delta, "robust_z": 1000.0,
            "baseline": None if mad is None else {"median": 0.0, "mad": mad, "n": 80}}  # fmt: skip


@pytest.mark.parametrize(
    ("delta", "mad", "z", "visible"),
    [
        (0.04, 0.0, 4.0, False),  # flat control: z passes, the 5 point bar decides
        (0.02, 0.0, 2.0, False),
        (0.06, 0.0, 6.0, True),
        (0.06, 0.01, 0.06 / (1.4826 * 0.01), True),  # noisy control: the z bar decides
        (0.06, 0.03, 0.06 / (1.4826 * 0.03), False),
        (0.06, None, None, False),
    ],
)
def test_a_flat_control_window_gets_the_explicit_floor(
    delta: float, mad: float | None, z: float | None, visible: bool
) -> None:
    """The digest's z is 1000 on a flat window; the rule ignores it and floors the scale at 0.01."""
    (found,) = error_ratio_signals({"payment": _result(delta, mad)})  # type: ignore[dict-item]
    assert found.robust_z == (None if z is None else pytest.approx(z))
    assert found.visible is visible
