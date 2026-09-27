"""Typed tool and action calls (ADR 0003): one closed model per tool and per remediation action.

Each member carries its name as a literal (`tool` or `action`) and its own typed fields, and the
members are joined in a discriminated union. The same model validates what a model proposes, what a
tool executes and what a `QuerySpec` replays, so a parameter cannot be accepted by one and rejected
by another, and no key outside the model reaches a tool.

The catalog is SPEC 6.4.1 v1 without `knowledge.*` and `code.*`, which join the union in M5.
Bounds (`k`, `limit`, `depth`, span counts) are enforced here, before any backend is queried.
Structured outputs cannot express numeric and length bounds, so the Anthropic SDK moves them into
field descriptions; pydantic still enforces them on every response.
"""

from datetime import timedelta
from typing import Annotated, Literal

from pydantic import AfterValidator, Field

from faultline.domain.base import Contract, TimeWindow

# Service names as the OpenTelemetry Demo sets `service.name`: lower case, digits, `.`, `_`, `-`.
ServiceName = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9._-]{0,62}$")]
TraceId = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
# flagd flag keys in the pinned demo are camelCase identifiers (`paymentFailure`).
FlagKey = Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9_]{0,63}$")]
# Free text a model writes into a query (search text, operation name): no control or format
# characters (Unicode Cc and Cf), so nothing invisible or line-breaking reaches a backend or the
# ledger. Backends still pass it as a bound value, never inside a query string (M1 slice 4 and 6).
QueryText = Annotated[str, Field(min_length=1, max_length=200, pattern=r"^[^\p{Cc}\p{Cf}]+$")]
TopK = Annotated[int, Field(ge=1, le=20)]
LogLimit = Annotated[int, Field(ge=1, le=50)]  # SPEC 6.4.1: logs.search returns at most 50 lines
Depth = Annotated[int, Field(ge=1, le=3)]

KpiMetric = Literal[
    "rps",
    "error_ratio",
    "latency_p50_ms",
    "latency_p95_ms",
    "latency_p99_ms",
    "cpu_cores",
    "memory_bytes",
]
"""The per-service series `metrics.compare` can read. The metric catalog (M1 slice 2) defines one
PromQL template for each name."""

LogLevel = Literal["trace", "debug", "info", "warn", "error", "fatal"]

MAX_CALL_WINDOW = timedelta(hours=24)


def _at_most_one_day(window: TimeWindow) -> TimeWindow:
    if window.end - window.start > MAX_CALL_WINDOW:
        raise ValueError("a call window spans at most 24 hours")
    return window


# A window a model writes into a call. Bounded, so one call cannot scan a backend's whole
# retention. The tool layer also clamps it to the investigation's range (M1 slice 3).
CallWindow = Annotated[TimeWindow, AfterValidator(_at_most_one_day)]


class Call(Contract):
    """Base for tool and action calls: closed, immutable, finite (as every contract)."""


class MetricsServiceKpis(Call):
    """RED plus saturation for one service, against its baseline."""

    tool: Literal["metrics.service_kpis"]
    service: ServiceName
    window: CallWindow


class MetricsCompare(Call):
    """One metric of one service, incident window against baseline window."""

    tool: Literal["metrics.compare"]
    service: ServiceName
    metric: KpiMetric
    window: CallWindow
    baseline: CallWindow


class MetricsTopAnomalies(Call):
    """The most anomalous series across all services."""

    tool: Literal["metrics.top_anomalies"]
    window: CallWindow
    k: TopK


class LogsTemplates(Call):
    """Log template clusters of one service."""

    tool: Literal["logs.templates"]
    service: ServiceName
    window: CallWindow
    min_level: LogLevel
    k: TopK


class LogsNewTemplates(Call):
    """Log templates present in the window and absent from the baseline."""

    tool: Literal["logs.new_templates"]
    window: CallWindow
    baseline: CallWindow
    k: TopK


class LogsSearch(Call):
    """Targeted text search in the logs of one service."""

    tool: Literal["logs.search"]
    service: ServiceName
    text: QueryText
    window: CallWindow
    limit: LogLimit


class TracesErrorHotspots(Call):
    """Where errors originate: service and operation with the highest error counts."""

    tool: Literal["traces.error_hotspots"]
    window: CallWindow
    k: TopK


class TracesLatencyBreakdown(Call):
    """Per-service share of self time on the critical path of one entry operation."""

    tool: Literal["traces.latency_breakdown"]
    service: ServiceName
    operation: QueryText
    window: CallWindow
    baseline: CallWindow


class TracesGet(Call):
    """One trace, condensed to at most 60 spans."""

    tool: Literal["traces.get"]
    trace_id: TraceId


class TopologyGraph(Call):
    """The whole service graph with call volumes."""

    tool: Literal["topology.graph"]


class TopologyNeighbors(Call):
    """Callers and callees of one service, up to `depth` hops."""

    tool: Literal["topology.neighbors"]
    service: ServiceName
    depth: Depth


class TopologyBlastRadius(Call):
    """Services that depend on one service, directly or through others, up to `depth` hops."""

    tool: Literal["topology.blast_radius"]
    service: ServiceName
    depth: Depth


class ChangesRecent(Call):
    """Deploys, flag changes and configuration changes in the window, optionally for one service."""

    tool: Literal["changes.recent"]
    window: CallWindow
    service: ServiceName | None


class StatusUpstream(Call):
    """Current incidents of one external provider, from its public status page."""

    tool: Literal["status.upstream"]
    provider: Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9-]{0,62}$")]


AnyToolCall = (
    MetricsServiceKpis
    | MetricsCompare
    | MetricsTopAnomalies
    | LogsTemplates
    | LogsNewTemplates
    | LogsSearch
    | TracesErrorHotspots
    | TracesLatencyBreakdown
    | TracesGet
    | TopologyGraph
    | TopologyNeighbors
    | TopologyBlastRadius
    | ChangesRecent
    | StatusUpstream
)
ToolCall = Annotated[AnyToolCall, Field(discriminator="tool")]


def call_windows(call: Call) -> list[TimeWindow]:
    """Every window a call reads, in field order. Pure."""
    return [value for value in vars(call).values() if isinstance(value, TimeWindow)]


class DisableFlag(Call):
    """Set a flagd flag back to its `off` variant."""

    action: Literal["disable_flag"]
    flag: FlagKey


class RestartService(Call):
    action: Literal["restart_service"]
    service: ServiceName


class ScaleService(Call):
    action: Literal["scale_service"]
    service: ServiceName
    replicas: Annotated[int, Field(ge=1, le=10)]


class RollbackChange(Call):
    """Revert one change event from the change feed."""

    action: Literal["rollback_change"]
    # First character alphanumeric, so an id can never read as a command-line option (`--force`).
    # The executor (M7) looks the id up in the change feed and runs the rollback that record
    # stores; the id itself is never an argument.
    change_id: Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")]


class Escalate(Call):
    """Hand the incident to a human team."""

    action: Literal["escalate"]
    team: Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9-]{0,62}$")]


AnyActionCall = DisableFlag | RestartService | ScaleService | RollbackChange | Escalate
ActionCall = Annotated[AnyActionCall, Field(discriminator="action")]


def action_target(call: AnyActionCall) -> str:
    """What the action acts on: a flag, a service, a change or a team. Pure."""
    match call:
        case DisableFlag():
            return call.flag
        case RestartService() | ScaleService():
            return call.service
        case RollbackChange():
            return call.change_id
        case Escalate():
            return call.team
