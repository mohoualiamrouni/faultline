"""A fake demo: one `httpx2.MockTransport` that answers as the demo's Prometheus, Jaeger,
OpenSearch and Alertmanager do, over a fixed set of data (M1 slice 7).

It serves the parts of each API the live readers use, with the semantics checked in slice 6a:
- Prometheus `query_range`: the stored points of the query on the requested grid, inclusive;
- Jaeger API v3 under `/jaeger/ui`: a search finds a trace when a span of the service starts in
  `[startTimeMin, startTimeMax]` (both included), returns at most `searchDepth` traces (the latest
  first, as the memory store walks its ring backwards), whole; 404 when nothing matches;
  `/api/dependencies` counts parent-child calls between services over the traces whose spans all
  start inside `[endTs - lookback, endTs]`;
- OpenSearch: a point in time, then pages sorted by (`@timestamp` in milliseconds, document
  order) with `search_after`, filtered by the reader's range, service term and severity clauses;
- Alertmanager `GET /api/v2/alerts`.

Two sources: the HTTP exchanges recorded on the demo (`from_recording`, real response shapes) and
canonical records written out in each backend's wire format (`from_contents`, for windows the
recording does not cover). Every request is kept in `requests`.
"""

import gzip
import json
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx2

from faultline.domain.base import TimeWindow
from faultline.domain.contracts import Alert
from faultline.telemetry.live import http
from faultline.telemetry.live.alertmanager import AlertmanagerReader
from faultline.telemetry.live.backend import LiveBackend
from faultline.telemetry.live.jaeger import JaegerReader
from faultline.telemetry.live.opensearch import OpenSearchReader
from faultline.telemetry.live.prometheus import PrometheusReader
from faultline.telemetry.metric_catalog import template
from faultline.telemetry.timeparse import EPOCH, from_iso8601
from faultline.telemetry.types import (
    LOG_LEVELS,
    ChangeEvent,
    LogRecord,
    Series,
    SpanRecord,
    select_changes,
)

PROMETHEUS_URL = "http://prometheus.test"
JAEGER_URL = "http://jaeger.test/jaeger/ui"
OPENSEARCH_URL = "http://opensearch.test"
ALERTMANAGER_URL = "http://alertmanager.test"
Matrix = list[tuple[dict[str, str], list[tuple[float, str]]]]


def _nanos(value: datetime) -> int:
    return (value - EPOCH) // timedelta(microseconds=1) * 1000


def _attr_list(values: dict[str, str]) -> list[dict[str, Any]]:
    return [{"key": key, "value": {"stringValue": value}} for key, value in values.items()]


def _service_of(resource: dict[str, Any]) -> str:
    for item in resource.get("attributes", []):
        if item.get("key") == "service.name":
            return str(item["value"].get("stringValue", ""))
    return "unknown_service"


@dataclass
class _Span:
    resource: dict[str, Any]
    raw: dict[str, Any]
    service: str
    trace_id: str
    start_ns: int


@dataclass
class ListChangeFeed:
    """The change feed as a list: `select_changes` over it, as Postgres returns."""

    changes: Sequence[ChangeEvent] = ()

    async def list(self, window: TimeWindow, *, service: str | None = None) -> list[ChangeEvent]:
        return select_changes(self.changes, window, service)


@dataclass
class FakeDemo:
    prometheus: dict[str, Matrix] = field(default_factory=dict)
    spans: list[_Span] = field(default_factory=list)
    hits: list[dict[str, Any]] = field(default_factory=list)  # `_source` documents
    alerts: list[dict[str, Any]] = field(default_factory=list)
    requests: list[httpx2.Request] = field(default_factory=list)

    # Building ---------------------------------------------------------------------------------

    def add_span(self, resource: dict[str, Any], raw: dict[str, Any]) -> None:
        self.spans.append(
            _Span(
                resource=resource,
                raw=raw,
                service=_service_of(resource),
                trace_id=str(raw["traceId"]).lower(),
                start_ns=int(raw["startTimeUnixNano"]),
            )
        )

    @classmethod
    def from_recording(cls, recording: Path) -> "FakeDemo":
        """The data of a recording under `tests/fixtures/http/` (gzipped exchanges)."""
        exchanges = json.loads(gzip.decompress((recording / "exchanges.json.gz").read_bytes()))
        demo = cls()
        seen_spans: set[tuple[str, str]] = set()
        seen_hits: set[str] = set()
        for exchange in exchanges:
            path, body = exchange["path"], exchange["response"]
            if exchange["status"] != 200:
                continue
            if path.endswith("/api/v1/query_range"):
                query = dict(exchange["params"])["query"]
                demo.prometheus[query] = [
                    (entry["metric"], [(float(ts), value) for ts, value in entry["values"]])
                    for entry in body["data"]["result"]
                ]
            elif "/api/v3/traces" in path:
                for resource_span in body["result"]["resourceSpans"]:
                    for scope in resource_span.get("scopeSpans", []):
                        for raw in scope.get("spans", []):
                            key = (raw["traceId"], raw["spanId"])
                            if key not in seen_spans and "startTimeUnixNano" in raw:
                                seen_spans.add(key)
                                demo.add_span(resource_span["resource"], raw)
            elif path == "/_search":
                for hit in body["hits"]["hits"]:
                    if hit["_id"] not in seen_hits:
                        seen_hits.add(hit["_id"])
                        demo.hits.append(hit["_source"])
        return demo

    @classmethod
    def from_contents(
        cls,
        series: Iterable[Series] = (),
        spans: Iterable[SpanRecord] = (),
        logs: Iterable[LogRecord] = (),
        alerts: Iterable[Alert] = (),
    ) -> "FakeDemo":
        """Canonical records written out as each backend sends them."""
        demo = cls()
        for entry in series:
            catalog = template(entry.metric)
            demo.prometheus.setdefault(catalog.promql, []).append(
                (
                    {catalog.service_label: entry.service},
                    [((p.ts - EPOCH).total_seconds(), repr(p.value)) for p in entry.points],
                )
            )
        codes = {"unset": 0, "ok": 1, "error": 2}
        for span in spans:
            start = _nanos(span.start_ts)
            demo.add_span(
                {"attributes": _attr_list({"service.name": span.service})},
                {
                    "traceId": span.trace_id,
                    "spanId": span.span_id,
                    "parentSpanId": span.parent_span_id or "",
                    "name": span.operation,
                    "startTimeUnixNano": str(start),
                    "endTimeUnixNano": str(start + round(span.duration_ms * 1_000_000)),
                    "status": {"code": codes[span.status_code]},
                    "attributes": _attr_list(span.attrs),
                },
            )
        for record in logs:
            demo.hits.append(
                {
                    "@timestamp": record.ts.isoformat().replace("+00:00", "Z"),
                    "body": record.body,
                    "severity": {"number": LOG_LEVELS.index(record.severity) * 4 + 1},
                    "attributes": dict(record.attrs),
                    "traceId": record.trace_id or "",
                    "resource": {"service.name": record.service},
                }
            )
        for alert in alerts:
            demo.add_alert(alert)
        return demo

    def live_backend(self, changes: Sequence[ChangeEvent] = ()) -> LiveBackend:
        transport = httpx2.MockTransport(self.handle)
        clients = [
            http.client(url, transport=transport)
            for url in (PROMETHEUS_URL, JAEGER_URL, OPENSEARCH_URL)
        ]
        return LiveBackend(
            prometheus=PrometheusReader(clients[0]),
            jaeger=JaegerReader(clients[1]),
            opensearch=OpenSearchReader(clients[2]),
            changes=ListChangeFeed(changes),
            identity="live:fake-demo",
            clients=clients,
        )

    def add_alert(self, alert: Alert) -> None:
        """An alert as Alertmanager's API v2 lists it, firing for an hour."""
        self.alerts.append(
            {
                "labels": {"alertname": alert.name, **alert.labels},
                "annotations": dict(alert.annotations),
                "fingerprint": alert.fingerprint,
                "startsAt": alert.starts_at.isoformat(),
                "endsAt": (alert.starts_at + timedelta(hours=1)).isoformat(),
                "updatedAt": alert.starts_at.isoformat(),
                "receivers": [{"name": "null"}],
                "status": {"state": "active", "silencedBy": [], "inhibitedBy": [],
                           "mutedBy": []},
            }
        )  # fmt: skip

    def alertmanager(self) -> AlertmanagerReader:
        transport = httpx2.MockTransport(self.handle)
        return AlertmanagerReader(http.client(ALERTMANAGER_URL, transport=transport))

    # Serving ----------------------------------------------------------------------------------

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        path, params = request.url.path, request.url.params
        if path == "/api/v1/query_range":
            return self._query_range(params)
        if path == "/jaeger/ui/api/v3/services":
            return httpx2.Response(200, json={"services": sorted({s.service for s in self.spans})})
        if path == "/jaeger/ui/api/v3/traces":
            return self._find_traces(params)
        if path.startswith("/jaeger/ui/api/v3/traces/"):
            ids = {path.rsplit("/", 1)[1]}
            return self._traces([s for s in self.spans if s.trace_id in ids])
        if path == "/jaeger/ui/api/dependencies":
            return self._dependencies(int(params["endTs"]), int(params["lookback"]))
        if path == "/otel-logs-*/_search/point_in_time" and request.method == "POST":
            return httpx2.Response(200, json={"pit_id": "fake-pit"})
        if path == "/_search/point_in_time" and request.method == "DELETE":
            return httpx2.Response(200, json={"pits": [{"pit_id": "fake-pit", "successful": True}]})
        if path == "/_search" and request.method == "POST":
            return self._search(json.loads(request.content))
        if path == "/api/v2/alerts":
            return httpx2.Response(200, json=self.alerts)
        return httpx2.Response(404, json={"error": "not found"})

    def _query_range(self, params: httpx2.QueryParams) -> httpx2.Response:
        start = (from_iso8601(params["start"]) - EPOCH).total_seconds()
        end = (from_iso8601(params["end"]) - EPOCH).total_seconds()
        step = float(params["step"].rstrip("s"))
        result = []
        for labels, values in self.prometheus.get(params["query"], []):
            points = [
                [ts, value]
                for ts, value in values
                if start <= ts <= end and (ts - start) % step == 0
            ]
            if points:
                result.append({"metric": labels, "values": points})
        return httpx2.Response(
            200, json={"status": "success", "data": {"resultType": "matrix", "result": result}}
        )

    def _find_traces(self, params: httpx2.QueryParams) -> httpx2.Response:
        low = _nanos(from_iso8601(params["query.startTimeMin"]))
        high = _nanos(from_iso8601(params["query.startTimeMax"]))
        if not low < high:
            return httpx2.Response(400, json={"error": "start time min must be before max"})
        depth = int(params.get("query.searchDepth", "100"))
        latest: dict[str, int] = {}
        for span in self.spans:
            if span.service == params["query.serviceName"] and low <= span.start_ns <= high:
                latest[span.trace_id] = max(latest.get(span.trace_id, 0), span.start_ns)
        chosen = set(sorted(latest, key=lambda t: (-latest[t], t))[:depth])
        return self._traces([s for s in self.spans if s.trace_id in chosen])

    def _traces(self, spans: list[_Span]) -> httpx2.Response:
        if not spans:
            return httpx2.Response(404, json={"error": {"httpCode": 404, "message": "not found"}})
        resource_spans = [
            {"resource": span.resource, "scopeSpans": [{"scope": {}, "spans": [span.raw]}]}
            for span in spans
        ]
        return httpx2.Response(200, json={"result": {"resourceSpans": resource_spans}})

    def _dependencies(self, end_ms: int, lookback_ms: int) -> httpx2.Response:
        low, high = (end_ms - lookback_ms) * 1_000_000, end_ms * 1_000_000
        by_trace: dict[str, list[_Span]] = {}
        for span in self.spans:
            by_trace.setdefault(span.trace_id, []).append(span)
        calls: Counter[tuple[str, str]] = Counter()
        for spans in by_trace.values():
            if not all(low <= span.start_ns <= high for span in spans):
                continue
            owner = {str(span.raw["spanId"]).lower(): span.service for span in spans}
            for span in spans:
                parent = owner.get(str(span.raw.get("parentSpanId", "")).lower())
                if parent is not None and parent != span.service:
                    calls[(parent, span.service)] += 1
        data = [
            {"parent": parent, "child": child, "callCount": count}
            for (parent, child), count in sorted(calls.items())
        ]
        return httpx2.Response(200, json={"data": data, "total": len(data), "errors": None})

    def _search(self, body: dict[str, Any]) -> httpx2.Response:
        matched = [
            (self._millis(source), index, source)
            for index, source in enumerate(self.hits)
            if all(self._matches(clause, source) for clause in body["query"]["bool"]["filter"])
        ]
        matched.sort(key=lambda item: (item[0], item[1]))
        after = body.get("search_after")
        if after is not None:
            matched = [item for item in matched if (item[0], item[1]) > (after[0], after[1])]
        page = matched[: body["size"]]
        hits = [{"_source": source, "sort": [ms, index]} for ms, index, source in page]
        return httpx2.Response(200, json={"pit_id": "fake-pit", "hits": {"hits": hits}})

    @staticmethod
    def _millis(source: dict[str, Any]) -> int:
        return (from_iso8601(source["@timestamp"]) - EPOCH) // timedelta(milliseconds=1)

    def _matches(self, clause: dict[str, Any], source: dict[str, Any]) -> bool:
        if "range" in clause and "@timestamp" in clause["range"]:
            bounds = clause["range"]["@timestamp"]
            return bool(bounds["gte"] <= self._millis(source) < bounds["lt"])
        if "term" in clause and "resource.service.name.keyword" in clause["term"]:
            resource = source.get("resource", {})
            return bool(
                resource.get("service.name") == clause["term"]["resource.service.name.keyword"]
            )
        if "bool" in clause:
            number = source.get("severity", {}).get("number", 0)
            for should in clause["bool"]["should"]:
                if "range" in should and number >= should["range"]["severity.number"]["gte"]:
                    return True
                if "term" in should and number == should["term"]["severity.number"]:
                    return True
            return False
        raise AssertionError(f"the fake demo does not know the clause {clause}")


__all__ = ["FakeDemo", "ListChangeFeed"]
