"""Spans, traces, services and the call graph from Jaeger 2.19.0 (checked against the v2.19.0
source on 2026-10-10, M1 plan slice 6a).

Every route is under the query service's `base_path`, `/jaeger/ui` in the demo's
`src/jaeger/config.yml` (jaegerquery `apiv3/http_gateway.go` l. 62-66 and `http_handler.go`
l. 136-143 prefix both API v3 and the internal `/api` routes), so `JAEGER_URL` ends in
`/jaeger/ui`. Endpoints:
- `GET /api/v3/traces` (FindTraces) with `query.serviceName`, `query.startTimeMin`,
  `query.startTimeMax` (RFC 3339; both required and `min < max`, else HTTP 400),
  `query.searchDepth` (default 100; above the memory store's `max_traces` Jaeger answers 500) and
  `query.rawTraces=true`; `GET /api/v3/traces/{trace_id}?rawTraces=true`; `GET /api/v3/services`.
  The answer is `{"result": {"resourceSpans": [...]}}` in OTLP JSON. No match is HTTP 404
  ("No traces found"), read as an empty result.
- Raw traces: without `rawTraces`, Jaeger runs its adjusters (`adjuster/standard.go`): it can
  give a server span a new id, drop duplicate spans and move attributes, so spans would no longer
  be what the services sent. Every call asks for raw traces.
- `GET /api/dependencies?endTs=&lookback=` (milliseconds): the call graph. Jaeger's API page
  marks it "Status: Internal" and the `/api` JSON API "intentionally undocumented and subject to
  change"; API v3 has no HTTP route for it and its gRPC `GetDependencies` is unimplemented at
  2.19.0. The memory store computes it from the stored traces that lie entirely inside
  `[endTs - lookback, endTs]`. A change of this endpoint breaks `topology` only, and replay reads
  the topology the snapshot recorded.

Spans are converted to `SpanRecord` (ids as lowercase hex, as pdata writes them; times from
`startTimeUnixNano` and `endTimeUnixNano`, decimal strings; status from the OTLP code; attribute
values as text). pdata omits a zero field, so a span without `startTimeUnixNano` started at the
epoch: it is skipped and counted in a log line. Then the snapshot's trace selection is applied
(`sampling.select_traces`), so live and replay count the same traces (M1 plan, contradiction 2).
An empty window is answered with no spans and no call (Jaeger refuses `min == max`; replay has
no span in an empty half-open window).

Limit, recorded for the parity check of slice 7: a search returns at most `SEARCH_DEPTH` traces per
service, and which ones Jaeger picks when there are more is Jaeger's choice; a snapshot holds every
kept trace of its window.
"""

import json
import re
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Final, Literal

import httpx2
from pydantic import JsonValue, ValidationError

from faultline.domain.base import TimeWindow
from faultline.domain.errors import BackendUnavailable, TimestampError, ToolError
from faultline.observability.logging import get_logger
from faultline.telemetry.live.http import JsonResponse, expect_ok, request_json
from faultline.telemetry.sampling import select_traces
from faultline.telemetry.timeparse import from_unix_nanos, to_rfc3339, to_unix_nanos
from faultline.telemetry.types import SpanRecord, TopologyEdge

BACKEND: Final = "jaeger"
SEARCH_DEPTH: Final = 100  # Jaeger's default for `query.searchDepth`
MAX_SERVICES: Final = 200
MAX_SPANS: Final = 50_000  # per answer, after the byte cap
MAX_FANOUT_SPANS: Final = 100_000  # distinct spans over every service of one search
TOPOLOGY_LOOKBACK: Final = timedelta(hours=1)
_TRACE_ID: Final = re.compile(r"[0-9a-f]{32}")
_HEX: Final = re.compile(r"[0-9a-fA-F]+")
_log = get_logger(__name__)
_STATUS: Final[dict[int | str, Literal["unset", "ok", "error"]]] = {
    0: "unset", 1: "ok", 2: "error",
    "STATUS_CODE_UNSET": "unset", "STATUS_CODE_OK": "ok", "STATUS_CODE_ERROR": "error",
}  # fmt: skip


def _id(value: JsonValue, size: int) -> str | None:
    """An OTLP id as lowercase hex of `size` bytes. The OTLP JSON encoding and pdata (which Jaeger
    2.19.0 marshals with) write ids as hex. Empty means absent. Pure."""
    if value in (None, ""):
        return None
    if not isinstance(value, str) or len(value) != 2 * size or not _HEX.fullmatch(value):
        raise ValueError("malformed id")
    return value.lower()


MAX_ANY_DEPTH: Final = 8  # nesting of arrayValue / kvlistValue kept; deeper is "[nested]"
MAX_ANY_NODES: Final = 2000  # values kept per attribute; the rest are dropped
MAX_VALUE_CHARS: Final = 4096  # per string, and for the whole attribute text


class _Budget:
    def __init__(self) -> None:
        self.nodes = MAX_ANY_NODES


def _any_tree(value: JsonValue, depth: int, budget: _Budget) -> JsonValue:
    """An OTLP `AnyValue` as a JSON value: strings cut at `MAX_VALUE_CHARS`, numbers and booleans
    as OTLP JSON writes them, arrays and key-value lists as lists and objects, at most
    `MAX_ANY_DEPTH` deep and `MAX_ANY_NODES` values in all. Built once and serialized once by
    the caller: re-encoding each level as text doubled the size per level (security review of
    slice 6, finding 1). Pure."""
    budget.nodes -= 1
    if budget.nodes < 0 or not isinstance(value, dict) or len(value) != 1:
        return ""
    ((kind, inner),) = value.items()
    if kind in ("stringValue", "intValue", "doubleValue", "boolValue", "bytesValue"):
        if isinstance(inner, str):
            return inner[:MAX_VALUE_CHARS]
        return inner if isinstance(inner, int | float | bool) else ""
    if kind not in ("arrayValue", "kvlistValue") or not isinstance(inner, dict):
        return ""
    if depth >= MAX_ANY_DEPTH:
        return "[nested]"
    items = inner.get("values", [])
    if not isinstance(items, list):
        return [] if kind == "arrayValue" else {}
    if kind == "arrayValue":
        return [_any_tree(item, depth + 1, budget) for item in items[: max(budget.nodes, 0)]]
    out: dict[str, JsonValue] = {}
    for item in items[: max(budget.nodes, 0)]:
        if isinstance(item, dict) and isinstance(item.get("key"), str):
            out.setdefault(
                str(item["key"])[:MAX_VALUE_CHARS], _any_tree(item.get("value"), depth + 1, budget)
            )
    return out


def any_value_text(value: JsonValue) -> str:
    """An OTLP `AnyValue` as text: strings as they are, numbers and booleans in JSON form, arrays
    and key-value lists as compact JSON (keys sorted). At most `MAX_VALUE_CHARS`. Pure."""
    tree = _any_tree(value, 0, _Budget())
    text = (
        tree if isinstance(tree, str) else json.dumps(tree, sort_keys=True, separators=(",", ":"))
    )
    return text[:MAX_VALUE_CHARS]


def attributes(value: JsonValue) -> dict[str, str]:
    """OTLP `[{"key": ..., "value": AnyValue}]` as a text map (the first value of a repeated key
    wins, as OTLP says keys are unique). At most `MAX_ANY_NODES` attributes. Pure."""
    out: dict[str, str] = {}
    if isinstance(value, list):
        for item in value[:MAX_ANY_NODES]:
            if isinstance(item, dict) and isinstance(item.get("key"), str):
                out.setdefault(
                    str(item["key"])[:MAX_VALUE_CHARS], any_value_text(item.get("value"))
                )
    return out


def parse_spans(body: JsonValue) -> list[SpanRecord]:
    """The spans of an API v3 answer (`{"result": {"resourceSpans": [...]}}`). Pure.

    A malformed span raises `BackendUnavailable` with a fixed message, never its content."""
    result = body.get("result") if isinstance(body, dict) else None
    resource_spans = result.get("resourceSpans", []) if isinstance(result, dict) else None
    if not isinstance(resource_spans, list):
        raise BackendUnavailable(f"{BACKEND} answer has no resourceSpans")
    spans: list[SpanRecord] = []
    skipped = 0
    try:
        for resource_span in resource_spans:
            resource = resource_span.get("resource", {}) if isinstance(resource_span, dict) else {}
            service = attributes(resource.get("attributes") if isinstance(resource, dict) else None)
            name = service.get("service.name") or "unknown_service"
            scopes = resource_span.get("scopeSpans", []) if isinstance(resource_span, dict) else []
            for scope in scopes if isinstance(scopes, list) else []:
                raw_spans = scope.get("spans", []) if isinstance(scope, dict) else []
                for raw in raw_spans if isinstance(raw_spans, list) else []:
                    if isinstance(raw, dict) and "startTimeUnixNano" not in raw:
                        skipped += 1
                        continue
                    spans.append(_span(raw, name))
                    if len(spans) > MAX_SPANS:
                        raise BackendUnavailable(
                            f"{BACKEND} answer has more than {MAX_SPANS} spans"
                        )
    except (
        KeyError,
        ValueError,
        TypeError,
        AttributeError,
        TimestampError,
        ValidationError,
    ) as error:
        raise BackendUnavailable(f"{BACKEND} answer has a malformed span") from error
    if skipped:
        _log.info("jaeger_spans_without_start_skipped", skipped=skipped)
    return spans


def _span(raw: JsonValue, service: str) -> SpanRecord:
    if not isinstance(raw, dict):
        raise ValueError("malformed span")
    start = from_unix_nanos(raw["startTimeUnixNano"])  # type: ignore[arg-type]
    end = from_unix_nanos(raw.get("endTimeUnixNano", raw["startTimeUnixNano"]))  # type: ignore[arg-type]
    status = raw.get("status") or {}
    code = status.get("code", 0) if isinstance(status, dict) else 0
    return SpanRecord(
        trace_id=_id(raw.get("traceId"), 16) or "",
        span_id=_id(raw.get("spanId"), 8) or "",
        parent_span_id=_id(raw.get("parentSpanId"), 8),
        service=service,
        operation=str(raw.get("name", "")),
        start_ts=start,
        duration_ms=max(0.0, (end - start) / timedelta(milliseconds=1)),
        status_code=_STATUS.get(code if isinstance(code, int | str) else 0, "unset"),
        attrs=attributes(raw.get("attributes")),
    )


def parse_services(body: JsonValue) -> list[str]:
    services = body.get("services") if isinstance(body, dict) else None
    if not isinstance(services, list) or len(services) > MAX_SERVICES:
        raise BackendUnavailable(f"{BACKEND} services answer is malformed or too long")
    return sorted({name for name in services if isinstance(name, str) and name})


def parse_dependencies(body: JsonValue) -> list[TopologyEdge]:
    """Legacy `/api/dependencies`: `{"data": [{"parent", "child", "callCount"}]}`. Pure."""
    data = body.get("data") if isinstance(body, dict) else None
    if not isinstance(data, list):
        raise BackendUnavailable(f"{BACKEND} dependencies answer is malformed")
    calls: dict[tuple[str, str], int] = {}
    try:
        for link in data:
            if not isinstance(link, dict):
                raise ValueError("malformed link")
            key = (str(link["parent"]), str(link["child"]))
            count = link.get("callCount", 0)
            if not key[0] or not key[1] or isinstance(count, bool) or not isinstance(count, int):
                raise ValueError("malformed link")
            calls[key] = calls.get(key, 0) + max(0, count)
    except (KeyError, TypeError, AttributeError, ValueError) as error:
        raise BackendUnavailable(f"{BACKEND} dependencies answer is malformed") from error
    return [TopologyEdge(caller=a, callee=b, calls=n) for (a, b), n in sorted(calls.items())]


def select(
    spans: list[SpanRecord],
    window: TimeWindow,
    *,
    service: str | None,
    errors_only: bool,
    limit: int,
) -> list[SpanRecord]:
    """What `find_spans` returns from whole traces: kept traces only, spans starting in the
    half-open window, canonical order, at most `limit`. Duplicates (one trace found through two
    services) count once. Pure."""
    unique = {(span.trace_id, span.span_id): span for span in spans}
    kept = select_traces(unique.values())
    chosen = [
        span
        for span in kept
        if window.start <= span.start_ts < window.end
        and (service is None or span.service == service)
        and (not errors_only or span.status_code == "error")
    ]
    chosen.sort(key=lambda span: (span.start_ts, span.trace_id, span.span_id))
    return chosen[:limit]


class JaegerReader:
    def __init__(self, http: httpx2.AsyncClient, clock: Callable[[], datetime]) -> None:
        self._http = http
        self._clock = clock

    async def services(self) -> list[str]:
        response = await request_json(self._http, BACKEND, "GET", "/api/v3/services")
        return parse_services(expect_ok(response, BACKEND))

    async def find_spans(
        self, window: TimeWindow, *, service: str | None, errors_only: bool, limit: int
    ) -> list[SpanRecord]:
        if window.start == window.end:
            return []
        unique: dict[tuple[str, str], SpanRecord] = {}
        for name in [service] if service is not None else await self.services():
            response = await request_json(
                self._http,
                BACKEND,
                "GET",
                "/api/v3/traces",
                params={
                    "query.serviceName": name,
                    "query.startTimeMin": to_rfc3339(window.start),
                    "query.startTimeMax": to_rfc3339(window.end),
                    "query.searchDepth": str(SEARCH_DEPTH),
                    "query.rawTraces": "true",
                },
            )
            # Deduplicated per answer (a trace touching N services comes back N times), with one
            # bound over the whole fan-out (security review of slice 6, finding 4).
            for span in _spans_or_empty(response):
                unique.setdefault((span.trace_id, span.span_id), span)
            if len(unique) > MAX_FANOUT_SPANS:
                _log.warning("jaeger_fanout_bound_reached", spans=len(unique))
                raise BackendUnavailable(
                    f"{BACKEND} search returned more than {MAX_FANOUT_SPANS} spans; narrow it"
                )
        return select(
            list(unique.values()), window, service=service, errors_only=errors_only, limit=limit
        )

    async def get_trace(self, trace_id: str) -> list[SpanRecord]:
        if not _TRACE_ID.fullmatch(trace_id):
            raise ToolError("a trace id is 32 lowercase hexadecimal characters")
        response = await request_json(
            self._http,
            BACKEND,
            "GET",
            f"/api/v3/traces/{trace_id}",
            params={"rawTraces": "true"},
        )
        spans = [span for span in _spans_or_empty(response) if span.trace_id == trace_id]
        return sorted(spans, key=lambda span: (span.start_ts, span.span_id))

    async def topology(self) -> list[TopologyEdge]:
        end = self._clock()
        response = await request_json(
            self._http,
            BACKEND,
            "GET",
            "/api/dependencies",
            params={
                "endTs": str(to_unix_nanos(end) // 1_000_000),
                "lookback": str(int(TOPOLOGY_LOOKBACK / timedelta(milliseconds=1))),
            },
        )
        return parse_dependencies(expect_ok(response, BACKEND))


def _spans_or_empty(response: JsonResponse) -> list[SpanRecord]:
    if response.status == 404:  # API v3 answers "No traces found" with 404
        return []
    return parse_spans(expect_ok(response, BACKEND))
