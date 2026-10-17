"""Trace tools (SPEC 6.4.1): `traces.error_hotspots`, `traces.latency_breakdown`, `traces.get`.

Both modes read the same kept traces: every trace with an error and a fixed share of the others
(`telemetry.sampling`, M1 plan contradiction 2), so counts over OK spans are samples, and the
digests say so; rates belong to `metrics.*`, which read span metrics. At most `MAX_SPANS` spans are
read per window; the digest says when that cap was reached.

- `error_hotspots` ranks where errors start: an origin is an error span none of whose children is
  an error span, so an error that propagates up a call chain is counted once, where it began.
- `latency_breakdown` gives each service's share of the entry operation's duration as self time
  (a span's duration minus its children's), window against baseline. Concurrent children can make
  the shares of a trace add up to more or less than one; the digest calls it self time, not a
  critical path.
- `get` prints one trace as a tree of at most `TREE_SPANS` spans, keeping every span on a path to
  an error first.

Service and operation names and attribute values come from telemetry: attributes are redacted
with the call's redaction version, and every such string is printed as a name or quoted value.
"""

from collections import defaultdict
from collections.abc import Sequence
from typing import Final

from pydantic import JsonValue

from faultline.domain.base import TimeWindow
from faultline.domain.calls import TracesErrorHotspots, TracesGet, TracesLatencyBreakdown
from faultline.security.redaction import Redactor
from faultline.telemetry.backend import TelemetryBackend
from faultline.telemetry.sampling import OK_TRACE_SAMPLE_PCT
from faultline.telemetry.types import SpanRecord
from faultline.tools import digests as fmt
from faultline.tools import untrusted
from faultline.tools.digests import Digest
from faultline.tools.registry import Bounds, JsonObject, ToolContext
from faultline.tools.windows import cover

MAX_SPANS: Final = 1000
TREE_SPANS: Final = 60
EXAMPLES: Final = 2
SHOWN_ATTRIBUTES: Final = 3
MAX_ATTRIBUTES: Final = 32
SAMPLING_NOTE: Final = (
    f"spans come from every error trace and {OK_TRACE_SAMPLE_PCT}% of OK traces;"
    " use metrics.* for rates"
)


def canonical(spans: Sequence[SpanRecord]) -> list[SpanRecord]:
    """Spans as the tools use them (security review of slice 4, finding 2): in canonical order,
    one span per (trace id, span id), the first in that order, and a span that names itself as
    its parent treated as a root. Cycles through several spans remain; every traversal below also
    keeps a visited set. Pure."""
    ordered = sorted(spans, key=lambda s: (s.start_ts, s.trace_id, s.span_id))
    seen: set[tuple[str, str]] = set()
    result = []
    for span in ordered:
        if (span.trace_id, span.span_id) in seen:
            continue
        seen.add((span.trace_id, span.span_id))
        if span.parent_span_id == span.span_id:
            span = span.model_copy(update={"parent_span_id": None})
        result.append(span)
    return result


def _span_json(span: SpanRecord, rules: Redactor) -> JsonObject:
    return {
        "trace_id": span.trace_id,
        "span_id": span.span_id,
        "parent_span_id": span.parent_span_id,
        "service": fmt.clean_name(span.service, rules),
        "operation": fmt.clean(span.operation, rules),
        "start_ts": span.start_ts.isoformat(),
        "duration_ms": span.duration_ms,
        "status_code": span.status_code,
        "attrs": _attrs_json(span.attrs, rules),
    }


def _attrs_json(attrs: dict[str, str], rules: Redactor) -> JsonObject:
    """At most `MAX_ATTRIBUTES` attributes, in key order; keys and values cleaned with the call's
    redaction version (a key can hold a secret or an instruction too)."""
    kept = sorted(attrs.items())[:MAX_ATTRIBUTES]
    return {fmt.clean_name(key, rules): fmt.clean(rules.value(key, value), rules)
            for key, value in kept}  # fmt: skip


def origins(spans: Sequence[SpanRecord]) -> list[SpanRecord]:
    """Error spans with no error child, in input order. Pure."""
    errors = {(s.trace_id, s.span_id) for s in spans if s.status_code == "error"}
    parents_of_errors = {
        (s.trace_id, s.parent_span_id)
        for s in spans
        if s.status_code == "error" and s.parent_span_id
    }
    return [s for s in spans if (s.trace_id, s.span_id) in errors
            and (s.trace_id, s.span_id) not in parents_of_errors]  # fmt: skip


def _attributes(entry: JsonObject) -> str:
    attrs = entry["attrs"] if isinstance(entry["attrs"], dict) else {}
    shown = sorted(attrs.items())[:SHOWN_ATTRIBUTES]
    return ", ".join(f"{_value(key)}={_value(value)}" for key, value in shown)


def _value(value: JsonValue) -> str:
    """A string from telemetry, already cleaned in the full result: quoted and tag-safe."""
    return untrusted.tag_safe(fmt.quoted(str(value)))


def _flagged(values: Sequence[JsonValue]) -> int:
    return sum(untrusted.looks_like_instruction(str(value)) for value in values)


def _texts(entry: JsonObject, *keys: str) -> list[JsonValue]:
    texts = [entry[key] for key in keys if key in entry]
    attrs = entry.get("attrs")
    if isinstance(attrs, dict):
        texts += [*attrs.keys(), *attrs.values()]
    return texts


class ErrorHotspots:
    bounds: Bounds = "events"

    def query_window(self, call: TracesErrorHotspots, context: ToolContext) -> TimeWindow:
        return call.window

    async def fetch(
        self,
        call: TracesErrorHotspots,
        window: TimeWindow,
        backend: TelemetryBackend,
        rules: Redactor,
    ) -> JsonObject:
        spans = canonical(await backend.find_spans(call.window, errors_only=True, limit=MAX_SPANS))
        groups: dict[tuple[str, str], JsonObject] = {}
        error_counts: dict[tuple[str, str], int] = defaultdict(int)
        for span in spans:
            error_counts[(span.service, span.operation)] += 1
        for span in origins(spans):
            key = (span.service, span.operation)
            entry = groups.setdefault(key, {
                "service": fmt.clean_name(span.service, rules),
                "operation": fmt.clean(span.operation, rules),
                "origin_count": 0,
                "error_span_count": error_counts[key],
                "example_trace_ids": [],
                "attrs": _span_json(span, rules)["attrs"],
            })  # fmt: skip
            entry["origin_count"] = int(str(entry["origin_count"])) + 1
            examples = entry["example_trace_ids"]
            if isinstance(examples, list) and len(examples) < EXAMPLES:
                examples.append(span.trace_id)
        ranked = sorted(groups.values(), key=lambda g: (-int(str(g["origin_count"])),
                        str(g["service"]), str(g["operation"])))  # fmt: skip
        return {
            "error_spans_read": len(spans),
            "capped": len(spans) >= MAX_SPANS,
            "groups": list[JsonValue](ranked),
        }

    def render(self, call: TracesErrorHotspots, window: TimeWindow, result: JsonObject) -> Digest:
        groups = _objects(result["groups"])
        shown = groups[: call.k]
        flagged = sum(_flagged(_texts(g, "service", "operation")) for g in shown)
        opening, closing = untrusted.data_block("traces.error_hotspots")
        header = [
            f"traces.error_hotspots window={fmt.window(call.window)}: {len(groups)} origin(s)"
            f" from {result['error_spans_read']} error span(s)"
            + (f" (capped at {MAX_SPANS})" if result["capped"] else "")
            + (f"; {flagged} value(s) flagged as instruction-like" if flagged else ""),
            "origin = an error span with no error child (where the error starts); " + SAMPLING_NOTE,
            *opening,
        ]
        rows = [
            f"{_value(g['service'])} {_value(g['operation'])}:"
            f" origin of {g['origin_count']} error trace(s), {g['error_span_count']} error span(s)"
            f" in all; e.g. {', '.join(str(t) for t in _list(g['example_trace_ids']))}"
            + (f"; {attrs}" if (attrs := _attributes(g)) else "")
            for g in shown
        ]
        return Digest(header, rows, closing)


def self_time_shares(
    spans: Sequence[SpanRecord], service: str, operation: str
) -> dict[str, list[float]]:
    """For each trace whose entry span is (service, operation): each service's self time as a
    share of the entry span's duration. Returns service -> one share per trace. Pure."""
    by_trace: dict[str, list[SpanRecord]] = defaultdict(list)
    for span in spans:
        by_trace[span.trace_id].append(span)
    shares: dict[str, list[float]] = defaultdict(list)
    for trace in by_trace.values():
        entry = next((s for s in trace if s.service == service and s.operation == operation), None)
        if entry is None or entry.duration_ms <= 0:
            continue
        children: dict[str, list[SpanRecord]] = defaultdict(list)
        for span in trace:
            if span.parent_span_id:
                children[span.parent_span_id].append(span)
        per_service: dict[str, float] = defaultdict(float)
        stack = [entry]
        visited: set[str] = set()
        while stack:
            span = stack.pop()
            if span.span_id in visited:  # a cycle through parent ids
                continue
            visited.add(span.span_id)
            kids = children.get(span.span_id, [])
            own = max(0.0, span.duration_ms - sum(kid.duration_ms for kid in kids))
            per_service[span.service] += own
            stack.extend(kids)
        for name, total in per_service.items():
            shares[name].append(total / entry.duration_ms)
    return shares


class LatencyBreakdown:
    bounds: Bounds = "events"

    def query_window(self, call: TracesLatencyBreakdown, context: ToolContext) -> TimeWindow:
        return cover(call.baseline, call.window)

    async def fetch(
        self,
        call: TracesLatencyBreakdown,
        window: TimeWindow,
        backend: TelemetryBackend,
        rules: Redactor,
    ) -> JsonObject:
        during = canonical(await backend.find_spans(call.window, limit=MAX_SPANS))
        before = canonical(await backend.find_spans(call.baseline, limit=MAX_SPANS))
        now = self_time_shares(during, call.service, call.operation)
        then = self_time_shares(before, call.service, call.operation)
        services = sorted(set(now) | set(then))
        rows: list[JsonValue] = [
            {
                "service": fmt.clean_name(name, rules),
                "share": _mean(now.get(name)),
                "baseline_share": _mean(then.get(name)),
                "traces": len(now.get(name, [])),
                "baseline_traces": len(then.get(name, [])),
            }
            for name in services
        ]
        return {
            "capped": len(during) >= MAX_SPANS or len(before) >= MAX_SPANS,
            "entry_traces": len(now.get(call.service, [])),
            "baseline_entry_traces": len(then.get(call.service, [])),
            "services": rows,
        }

    def render(
        self, call: TracesLatencyBreakdown, window: TimeWindow, result: JsonObject
    ) -> Digest:
        header = [
            f"traces.latency_breakdown entry={call.service}"
            f" {untrusted.tag_safe(fmt.quoted(call.operation))} window={fmt.window(call.window)}"
            f" baseline={fmt.window(call.baseline)}: {result['entry_traces']} trace(s) now,"
            f" {result['baseline_entry_traces']} in the baseline"
            + (f" (capped at {MAX_SPANS} spans)" if result["capped"] else ""),
            "share = mean self time of the service / entry span duration (not a critical path); "
            + SAMPLING_NOTE,
        ]
        entries = sorted(_objects(result["services"]), key=lambda e: -(_float(e["share"]) or 0.0))
        flagged = _flagged([e["service"] for e in entries])
        opening, closing = untrusted.data_block("traces.latency_breakdown")
        if flagged:
            header[0] += f"; {flagged} name(s) flagged as instruction-like"
        rows = [
            f"{_value(e['service'])}: {_pct(e['share'])} now"
            f" vs {_pct(e['baseline_share'])} baseline"
            for e in entries
        ]
        return Digest([*header, *opening], rows, closing)


class Get:
    bounds: Bounds = "events"

    def query_window(self, call: TracesGet, context: ToolContext) -> TimeWindow:
        return context.event_window

    async def fetch(
        self,
        call: TracesGet,
        window: TimeWindow,
        backend: TelemetryBackend,
        rules: Redactor,
    ) -> JsonObject:
        """The trace's spans that start in the window, the events' range up to now (security
        review, 2026-10-17): a replayed trace is whole and may hold spans after "now", and live
        Jaeger may hold traces the snapshot never recorded, so both modes keep the same spans."""
        found = canonical(await backend.get_trace(call.trace_id))
        spans = [span for span in found if window.start <= span.start_ts <= window.end]
        return {
            "trace_id": call.trace_id,
            "spans": [_span_json(span, rules) for span in spans],
            "outside_window": len(found) - len(spans),
        }

    def render(self, call: TracesGet, window: TimeWindow, result: JsonObject) -> Digest:
        spans = _objects(result["spans"])
        outside = result["outside_window"]
        note = f"; {outside} span(s) start outside {fmt.window(window)}" if outside else ""
        if not spans:
            return Digest([f"traces.get trace_id={call.trace_id}: not found{note}"])
        chosen = tree_selection(spans, TREE_SPANS)
        header = [
            f"traces.get trace_id={call.trace_id}: {len(spans)} span(s)"
            + (
                f", showing {len(chosen)} (every error path first)"
                if len(chosen) < len(spans)
                else ""
            )
            + note,
            "indent = depth; service operation duration [error]",
        ]
        flagged = sum(_flagged(_texts(s, "service", "operation")) for _, s in chosen)
        if flagged:
            header[0] += f"; {flagged} value(s) flagged as instruction-like"
        opening, closing = untrusted.data_block("traces.get")
        rows = [
            f"{'  ' * depth}{_value(s['service'])} {_value(s['operation'])}"
            f" {fmt.num(_float(s['duration_ms']))} ms"
            + (" [error]" if s["status_code"] == "error" else "")
            for depth, s in chosen
        ]
        return Digest([*header, *opening], rows, closing)


def tree_selection(spans: list[JsonObject], limit: int) -> list[tuple[int, JsonObject]]:
    """At most `limit` spans in tree order (depth first, children by start time), keeping every
    span on a path from a root to an error span before any other span. Pure."""
    by_id = {str(s["span_id"]): s for s in spans}
    children: dict[str, list[JsonObject]] = defaultdict(list)
    roots: list[JsonObject] = []
    for span in spans:
        parent = span["parent_span_id"]
        if isinstance(parent, str) and parent in by_id:
            children[parent].append(span)
        else:
            roots.append(span)  # a root, or an orphan whose parent was not recorded
    key = lambda s: (str(s["start_ts"]), str(s["span_id"]))  # noqa: E731
    keep: set[str] = set()
    for span in sorted(spans, key=key):
        if span["status_code"] == "error":
            node: JsonObject | None = span
            while node is not None and str(node["span_id"]) not in keep:
                keep.add(str(node["span_id"]))
                parent = node["parent_span_id"]
                node = by_id.get(parent) if isinstance(parent, str) else None
    for span in sorted(spans, key=key):
        if len(keep) >= limit:
            break
        keep.add(str(span["span_id"]))
    ordered: list[tuple[int, JsonObject]] = []
    visited: set[str] = set()
    # Spans in a cycle of parent ids have no root: they are walked afterwards, as roots.
    for start in [*sorted(roots, key=key), *sorted(spans, key=key)]:
        stack = [(0, start)]
        while stack:
            depth, span = stack.pop()
            span_id = str(span["span_id"])
            if span_id in visited:
                continue
            visited.add(span_id)
            if span_id in keep:
                ordered.append((depth, span))
            for child in sorted(children.get(span_id, []), key=key, reverse=True):
                stack.append((depth + 1, child))
    return ordered[:limit]


def _mean(values: list[float] | None) -> float | None:
    return sum(values) / len(values) if values else None


def _float(value: JsonValue) -> float | None:
    return float(value) if isinstance(value, int | float) else None


def _pct(value: JsonValue) -> str:
    number = _float(value)
    return "n/a" if number is None else f"{100 * number:.1f}%"


def _list(value: JsonValue) -> list[JsonValue]:
    return value if isinstance(value, list) else []


def _objects(value: JsonValue) -> list[JsonObject]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []
