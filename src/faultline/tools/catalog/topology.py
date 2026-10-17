"""Topology tools (SPEC 6.4.1): `topology.graph`, `topology.neighbors`, `topology.blast_radius`.

The graph is the service call graph of the reference window, derived from the investigated
alert (ADR 0010; in replay mode, `topology.json` of the snapshot). `neighbors` follows edges both
ways; `blast_radius` follows them backwards, to the services that call the given one directly or
through others, which is what fails with it. The query window recorded in the evidence is the
reference window the graph comes from.

Service names come from telemetry, which anyone can write to: they are cleaned in the full result
and printed with `digests.name` (security review of slice 3, finding 1).
"""

from collections import deque
from collections.abc import Iterable

from pydantic import JsonValue

from faultline.domain.base import TimeWindow
from faultline.domain.calls import TopologyBlastRadius, TopologyGraph, TopologyNeighbors
from faultline.security.redaction import Redactor
from faultline.telemetry.backend import TelemetryBackend
from faultline.telemetry.types import TopologyEdge
from faultline.tools import digests as fmt
from faultline.tools.digests import Digest
from faultline.tools.registry import Bounds, JsonObject, ToolContext


def cleaned(edges: Iterable[TopologyEdge], rules: Redactor) -> list[TopologyEdge]:
    return [
        TopologyEdge(
            caller=fmt.clean_name(edge.caller, rules),
            callee=fmt.clean_name(edge.callee, rules),
            calls=edge.calls,
        )
        for edge in edges
    ]


def reach(edges: list[TopologyEdge], start: str, depth: int, *, forward: bool) -> dict[str, int]:
    """Services reachable from `start` within `depth` hops, with their distance. Pure."""
    step: dict[str, list[str]] = {}
    for edge in edges:
        source, target = (edge.caller, edge.callee) if forward else (edge.callee, edge.caller)
        step.setdefault(source, []).append(target)
    hops = {start: 0}
    queue = deque([start])
    while queue:
        node = queue.popleft()
        if hops[node] == depth:
            continue
        for neighbor in sorted(step.get(node, [])):
            if neighbor not in hops:
                hops[neighbor] = hops[node] + 1
                queue.append(neighbor)
    del hops[start]
    return hops


def _nodes(edges: list[TopologyEdge]) -> list[JsonValue]:
    names = {edge.caller for edge in edges} | {edge.callee for edge in edges}
    return list[JsonValue](sorted(names))


def _ranked(hops: dict[str, int]) -> list[JsonValue]:
    ordered = sorted(hops.items(), key=lambda item: (item[1], item[0]))
    return [{"service": service, "hops": count} for service, count in ordered]


class _FromReferenceWindow:
    bounds: Bounds = "investigation"

    def query_window(self, call: object, context: ToolContext) -> TimeWindow:
        return context.topology_window


class Graph(_FromReferenceWindow):
    async def fetch(
        self,
        call: TopologyGraph,
        window: TimeWindow,
        backend: TelemetryBackend,
        rules: Redactor,
    ) -> JsonObject:
        edges = cleaned(await backend.topology(window), rules)
        return {
            "nodes": _nodes(edges),
            "edges": [edge.model_dump(mode="json") for edge in edges],
        }

    def render(self, call: TopologyGraph, window: TimeWindow, result: JsonObject) -> Digest:
        edges = _items(result["edges"])
        header = [
            f"topology.graph from {fmt.window(window)}: {_count(result['nodes'])} services,"
            f" {len(edges)} call edges (caller -> callee: calls in the window)"
        ]
        rows = [
            f"{fmt.name(_text(edge['caller']))} -> {fmt.name(_text(edge['callee']))}:"
            f" {edge['calls']}"
            for edge in edges
        ]
        return Digest(header, rows)


class Neighbors(_FromReferenceWindow):
    async def fetch(
        self,
        call: TopologyNeighbors,
        window: TimeWindow,
        backend: TelemetryBackend,
        rules: Redactor,
    ) -> JsonObject:
        edges = cleaned(await backend.topology(window), rules)
        return {
            "service": call.service,
            "known": call.service in _nodes(edges),
            "callers": _ranked(reach(edges, call.service, call.depth, forward=False)),
            "callees": _ranked(reach(edges, call.service, call.depth, forward=True)),
        }

    def render(self, call: TopologyNeighbors, window: TimeWindow, result: JsonObject) -> Digest:
        header = [f"topology.neighbors service={call.service} depth={call.depth}"]
        if not result["known"]:
            return Digest([*header, _unknown(call.service, window)])
        rows = [_hop("caller ", entry) for entry in _items(result["callers"])]
        rows += [_hop("callee ", entry) for entry in _items(result["callees"])]
        return Digest(header, rows)


class BlastRadius(_FromReferenceWindow):
    async def fetch(
        self,
        call: TopologyBlastRadius,
        window: TimeWindow,
        backend: TelemetryBackend,
        rules: Redactor,
    ) -> JsonObject:
        edges = cleaned(await backend.topology(window), rules)
        return {
            "service": call.service,
            "known": call.service in _nodes(edges),
            "affected": _ranked(reach(edges, call.service, call.depth, forward=False)),
        }

    def render(self, call: TopologyBlastRadius, window: TimeWindow, result: JsonObject) -> Digest:
        affected = _items(result["affected"])
        header = [
            f"topology.blast_radius service={call.service} depth={call.depth}:"
            f" {len(affected)} service(s) call it directly or through others"
        ]
        if not result["known"]:
            return Digest([*header, _unknown(call.service, window)])
        return Digest(header, [_hop("", entry) for entry in affected])


def _count(value: object) -> int:
    return len(value) if isinstance(value, list) else 0


def _unknown(service: str, window: TimeWindow) -> str:
    return f"{service} is not in the topology of {fmt.window(window)}"


def _hop(role: str, entry: JsonObject) -> str:
    return f"{role}{fmt.name(_text(entry['service']))} ({entry['hops']} hop(s))"


def _text(value: JsonValue) -> str | None:
    return value if isinstance(value, str) else None


def _items(value: object) -> list[JsonObject]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []
