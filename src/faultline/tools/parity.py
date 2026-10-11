"""Parity: the same tool calls on two backends give the same digests (SPEC 4.2, M1 slice 7).

`compare` runs each call through a fresh registry on each backend, with the same investigation
range, control window, clock and timeout, and reports per call the two outcomes, digests and
`full_result_sha256`. Live mode and the replay of a snapshot recorded from it must agree on every
v1 tool (M1 acceptance criterion 1). The plan placed this module under `telemetry/`; it runs the
tool registry, and `telemetry` does not depend on `tools`, so it lives here.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime

from faultline.domain.base import TimeWindow
from faultline.domain.calls import AnyToolCall
from faultline.domain.contracts import Evidence
from faultline.telemetry.backend import TelemetryBackend
from faultline.tools.catalog import default_registry
from faultline.tools.evidence import InMemoryEvidenceSink
from faultline.tools.registry import DEFAULT_TIMEOUT_SECONDS, ToolContext

PARITY_AGENT = "cli"


@dataclass(frozen=True)
class Side:
    outcome: str
    digest: str
    full_result_sha256: str
    elapsed_ms: float


@dataclass(frozen=True)
class ParityResult:
    name: str
    tool: str
    left: Side
    right: Side

    @property
    def identical(self) -> bool:
        return (self.left.outcome, self.left.digest, self.left.full_result_sha256) == (
            self.right.outcome,
            self.right.digest,
            self.right.full_result_sha256,
        )


async def _run(
    call: AnyToolCall, backend: TelemetryBackend, sink: InMemoryEvidenceSink, context: ToolContext
) -> Side:
    result = await default_registry().call(context, call)
    row: Evidence = next(row for row in sink.rows if row.id == result.evidence_id)
    return Side(
        outcome=result.stats.outcome,
        digest=result.digest,
        full_result_sha256=row.full_result_sha256,
        elapsed_ms=result.stats.elapsed_ms,
    )


def _context(
    backend: TelemetryBackend,
    sink: InMemoryEvidenceSink,
    *,
    investigation_id: str,
    bounds: TimeWindow,
    topology_window: TimeWindow,
    clock: Callable[[], datetime],
    timeout_seconds: float,
) -> ToolContext:
    return ToolContext(
        investigation_id=investigation_id,
        agent=PARITY_AGENT,
        backend=backend,
        sink=sink,
        bounds=bounds,
        topology_window=topology_window,
        clock=clock,
        timeout_seconds=timeout_seconds,
    )


async def compare(
    calls: Mapping[str, AnyToolCall],
    left: TelemetryBackend,
    right: TelemetryBackend,
    *,
    bounds: TimeWindow,
    topology_window: TimeWindow,
    clock: Callable[[], datetime],
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> list[ParityResult]:
    """One result per call, in name order. Each call gets its own investigation on each side, so
    no call is answered from an earlier one's evidence."""
    results: list[ParityResult] = []
    for name, call in sorted(calls.items()):
        sides: list[Side] = []
        for backend in (left, right):
            sink = InMemoryEvidenceSink()
            context = _context(
                backend,
                sink,
                investigation_id=f"parity-{name}",
                bounds=bounds,
                topology_window=topology_window,
                clock=clock,
                timeout_seconds=timeout_seconds,
            )
            sides.append(await _run(call, backend, sink, context))
        results.append(ParityResult(name=name, tool=call.tool, left=sides[0], right=sides[1]))
    return results


def report(results: list[ParityResult]) -> str:
    """One line per call: identical or not, both outcomes, both hashes and timings."""
    lines = []
    for result in results:
        verdict = "identical" if result.identical else "DIFFERENT"
        lines.append(
            f"{result.name} ({result.tool}): {verdict};"
            f" {result.left.outcome} {result.left.full_result_sha256[:12]}"
            f" {result.left.elapsed_ms:.0f} ms |"
            f" {result.right.outcome} {result.right.full_result_sha256[:12]}"
            f" {result.right.elapsed_ms:.0f} ms"
        )
    return "\n".join(lines)
