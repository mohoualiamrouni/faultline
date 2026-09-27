"""The v1 tool catalog (SPEC 6.4.1): one handler per `ToolCall` member built so far.

Logs and traces tools arrive in slice 4; `knowledge.*` and `code.*` in M5.
"""

from collections.abc import Mapping
from types import MappingProxyType
from typing import Final

from faultline.tools.catalog import changes, metrics, status, topology
from faultline.tools.registry import ToolHandler, ToolRegistry

HANDLERS: Final[Mapping[str, ToolHandler]] = MappingProxyType(
    {
        "metrics.service_kpis": metrics.ServiceKpis(),
        "metrics.compare": metrics.Compare(),
        "metrics.top_anomalies": metrics.TopAnomalies(),
        "changes.recent": changes.Recent(),
        "topology.graph": topology.Graph(),
        "topology.neighbors": topology.Neighbors(),
        "topology.blast_radius": topology.BlastRadius(),
        "status.upstream": status.Upstream(),
    }
)
TELEMETRY_TOOLS: Final = frozenset(HANDLERS)
# Agent allowlists grow with the agents (M3, M4). The MCP server's clients get every telemetry
# tool (slice 8); investigating agents never get an action tool (CLAUDE.md rule 6).
DEFAULT_ALLOWLISTS: Final[Mapping[str, frozenset[str]]] = MappingProxyType(
    {"mcp": TELEMETRY_TOOLS, "cli": TELEMETRY_TOOLS}
)


def default_registry() -> ToolRegistry:
    """A registry with its own copies of the tables (read-only, shared by nobody)."""
    return ToolRegistry(
        handlers=MappingProxyType(dict(HANDLERS)),
        allowlists=MappingProxyType(dict(DEFAULT_ALLOWLISTS)),
    )
