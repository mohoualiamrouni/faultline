"""Log records from OpenSearch 3.7.0, as the demo's collector writes them (checked against the
OpenSearch 3.7.0 source and docs and the collector-contrib v0.155.0 exporter on 2026-10-10, M1 plan
slice 6a).

The collector's `opensearch` exporter (demo 3.1.0, `otelcol-config-observability.yml`) writes
logs in its default SS4O mapping to daily indices `otel-logs-yyyy-MM-dd`, named after the export
date, not the record's: the reader queries `otel-logs-*`. Fields: `@timestamp`, `body`,
`severity.text`, `severity.number`, `traceId`, `attributes`, and the service under
`resource."service.name"`.

Mapping: the demo removes `opensearch-system-templates` (`src/opensearch/Dockerfile` l. 30) and
the exporter installs no template, so every field is mapped dynamically. A string becomes `text`
(analyzed: `product-catalog` is indexed as two tokens) with a `keyword` subfield
(`ignore_above: 256`): the service filter is a `term` on `resource.service.name.keyword`.
`@timestamp` is detected as a `date` with millisecond resolution (sub-millisecond digits are
truncated, in the index and in range bounds), so the range is widened to whole milliseconds and
the exact half-open window is applied in Python on the full-precision `_source` timestamp.

Reading: a Point in Time over `otel-logs-*` (core API, no plugin), then pages of `PAGE_SIZE`
sorted by `@timestamp` then `_shard_doc` (a unique, PIT-only tiebreaker) with `search_after`,
then the PIT is deleted. The text is matched in Python as a substring of the lowercased body, the
same rule as replay (DuckDB `lower`). Reading stops once the first `limit` matches in replay's
order (time, service, body) are decided: after the `limit`-th match, every record in the same
millisecond is still read, since a later one may sort before it. At most `MAX_PAGES` pages are
read; a read that stops there returns `complete=False`. Model-written values (service, text) are
only term values, never query syntax (no `query_string`).
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Final

import httpx2
from pydantic import JsonValue, ValidationError

from faultline.domain.base import TimeWindow
from faultline.domain.calls import LogLevel
from faultline.domain.errors import BackendUnavailable, TimestampError
from faultline.observability.logging import get_logger
from faultline.telemetry.live.http import expect_ok, request_json
from faultline.telemetry.timeparse import EPOCH, from_iso8601, from_unix_millis
from faultline.telemetry.types import LOG_LEVELS, LogPage, LogRecord, severity_from_number

BACKEND: Final = "opensearch"
INDEX: Final = "otel-logs-*"
PAGE_SIZE: Final = 1000
MAX_PAGES: Final = 20  # at most 20,000 records read per call
PIT_KEEP_ALIVE: Final = "1m"
MAX_PIT_ID: Final = 8192
_MS: Final = timedelta(milliseconds=1)
_TRACE_HEX: Final = frozenset("0123456789abcdef")
_log = get_logger(__name__)


def millis(value: datetime) -> int:
    """Epoch milliseconds, rounded down, as OpenSearch stores a `date`. Pure."""
    return (value - EPOCH) // _MS


def millis_range(window: TimeWindow) -> tuple[int, int]:
    """`[gte, lt)` in epoch milliseconds covering the window: the start rounded down, the end
    rounded up, so no record of the window is lost to the index's millisecond resolution. Pure."""
    end = millis(window.end)
    return millis(window.start), end if EPOCH + end * _MS == window.end else end + 1


def query_body(
    window: TimeWindow,
    *,
    service: str | None,
    min_severity: LogLevel | None,
    pit_id: str,
    search_after: list[JsonValue] | None = None,
    size: int = PAGE_SIZE,
) -> dict[str, JsonValue]:
    """One page of the PIT search: a filter-only bool query, sorted by time then `_shard_doc`.
    Pure.

    A severity number of 0 (unspecified) counts as info, as `severity_from_number` says, so it
    matches when the minimum is info or below."""
    gte, lt = millis_range(window)
    filters: list[JsonValue] = [
        {"range": {"@timestamp": {"gte": gte, "lt": lt, "format": "epoch_millis"}}}
    ]
    if service is not None:
        filters.append({"term": {"resource.service.name.keyword": service}})
    if min_severity is not None and min_severity != "trace":
        lowest = LOG_LEVELS.index(min_severity) * 4 + 1  # SeverityNumber of the level's first value
        severity: list[JsonValue] = [{"range": {"severity.number": {"gte": lowest}}}]
        if LOG_LEVELS.index(min_severity) <= LOG_LEVELS.index("info"):
            severity.append({"term": {"severity.number": 0}})
        filters.append({"bool": {"should": severity, "minimum_should_match": 1}})
    body: dict[str, JsonValue] = {
        "size": size,
        "track_total_hits": False,
        "pit": {"id": pit_id, "keep_alive": PIT_KEEP_ALIVE},
        "sort": [{"@timestamp": {"order": "asc"}}, {"_shard_doc": {"order": "asc"}}],
        "query": {"bool": {"filter": filters}},
    }
    if search_after is not None:
        body["search_after"] = search_after
    return body


@dataclass
class Scan:
    """The matches of a paged read and whether the first `limit` of them are decided. Pure apart
    from its own state: feed it pages in sort order.

    Records come sorted by millisecond; replay orders by (time, service, body). Once `limit`
    matches are in, the `limit`-th one's millisecond is the boundary: every record up to the end
    of that millisecond is still read (one of them may sort first), and the first record after it
    ends the scan."""

    window: TimeWindow
    text: str | None
    limit: int
    matches: list[LogRecord] = field(default_factory=list)
    boundary_ms: int | None = None
    decided: bool = False

    def feed(self, hits: list[tuple[LogRecord, int]]) -> None:
        needle = self.text.lower() if self.text is not None else None
        for record, ms in hits:
            if self.boundary_ms is not None and ms > self.boundary_ms:
                self.decided = True
                return
            if not self.window.start <= record.ts < self.window.end:
                continue
            if needle is not None and needle not in record.body.lower():
                continue
            self.matches.append(record)
            if self.boundary_ms is None and len(self.matches) >= self.limit:
                self.boundary_ms = ms

    def page(self, complete: bool) -> LogPage:
        chosen = sorted(self.matches, key=lambda r: (r.ts, r.service, r.body))[: self.limit]
        return LogPage(records=tuple(chosen), complete=complete)


def parse_page(
    body: JsonValue, page_size: int = PAGE_SIZE
) -> tuple[list[tuple[LogRecord, int]], list[JsonValue] | None]:
    """The records of one page with their millisecond sort key, and the last hit's `sort`
    values for `search_after` (None for an empty page). Pure; a malformed hit raises
    `BackendUnavailable` with a fixed message."""
    hits = body.get("hits") if isinstance(body, dict) else None
    items = hits.get("hits") if isinstance(hits, dict) else None
    if not isinstance(items, list) or len(items) > page_size:
        raise BackendUnavailable(f"{BACKEND} answer has no hits or too many")
    out: list[tuple[LogRecord, int]] = []
    last: list[JsonValue] | None = None
    try:
        for hit in items:
            if not isinstance(hit, dict):
                raise ValueError("malformed hit")
            sort = hit["sort"]
            if not isinstance(sort, list) or len(sort) != 2:
                raise ValueError("malformed sort")
            ms, shard_doc = sort
            if not all(isinstance(v, int) and not isinstance(v, bool) for v in (ms, shard_doc)):
                raise ValueError("malformed sort")
            out.append((_record(hit["_source"]), ms))  # type: ignore[arg-type]
            last = sort
    except (KeyError, TypeError, ValueError, TimestampError, ValidationError) as error:
        raise BackendUnavailable(f"{BACKEND} answer has a malformed log record") from error
    return out, last


def parse_pit_id(body: JsonValue) -> str:
    pit_id = body.get("pit_id") if isinstance(body, dict) else None
    if not isinstance(pit_id, str) or not 0 < len(pit_id) <= MAX_PIT_ID:
        raise BackendUnavailable(f"{BACKEND} answer has no point-in-time id")
    return pit_id


def _record(source: JsonValue) -> LogRecord:
    if not isinstance(source, dict):
        raise ValueError("malformed record")
    resource = source.get("resource")
    service = _service(resource)
    severity = source.get("severity")
    number = severity.get("number", 0) if isinstance(severity, dict) else 0
    if isinstance(number, bool) or not isinstance(number, int):
        number = 0
    body = source.get("body", "")
    attrs = source.get("attributes")
    trace_id = source.get("traceId")
    return LogRecord(
        ts=_timestamp(source["@timestamp"]),
        service=service,
        severity=severity_from_number(number),
        body=body if isinstance(body, str) else str(body),
        attrs={str(k): _text(v) for k, v in attrs.items()} if isinstance(attrs, dict) else {},
        trace_id=trace_id if _is_trace_id(trace_id) else None,  # type: ignore[arg-type]
    )


def _service(resource: JsonValue) -> str:
    """`resource."service.name"`: SS4O stores resource attributes flat, with dotted keys; a
    nested object is accepted too."""
    if isinstance(resource, dict):
        flat = resource.get("service.name")
        if isinstance(flat, str) and flat:
            return flat
        nested = resource.get("service")
        if isinstance(nested, dict) and isinstance(nested.get("name"), str) and nested["name"]:
            return str(nested["name"])
    return "unknown_service"


def _timestamp(value: JsonValue) -> datetime:
    if isinstance(value, str):
        return from_iso8601(value)
    if isinstance(value, int) and not isinstance(value, bool):
        return from_unix_millis(value)
    raise ValueError("malformed timestamp")


def _text(value: JsonValue) -> str:
    return value if isinstance(value, str) else str(value)


def _is_trace_id(value: JsonValue) -> bool:
    return isinstance(value, str) and len(value) == 32 and set(value) <= _TRACE_HEX


class OpenSearchReader:
    def __init__(
        self, http: httpx2.AsyncClient, page_size: int = PAGE_SIZE, max_pages: int = MAX_PAGES
    ) -> None:
        self._http = http
        self._page_size = page_size
        self._max_pages = max_pages

    async def search_logs(
        self,
        window: TimeWindow,
        *,
        service: str | None,
        min_severity: LogLevel | None,
        text: str | None,
        limit: int,
    ) -> LogPage:
        if limit < 1 or window.start == window.end:
            return LogPage(records=())
        opened = await request_json(
            self._http,
            BACKEND,
            "POST",
            f"/{INDEX}/_search/point_in_time",
            params={"keep_alive": PIT_KEEP_ALIVE},
        )
        if opened.status == 404:  # no log index yet
            return LogPage(records=())
        pit = [parse_pit_id(expect_ok(opened, BACKEND))]  # the latest id, deleted at the end
        try:
            return await self._scan(window, service, min_severity, text, limit, pit)
        finally:
            await self._close(pit[0])

    async def _scan(
        self,
        window: TimeWindow,
        service: str | None,
        min_severity: LogLevel | None,
        text: str | None,
        limit: int,
        pit: list[str],
    ) -> LogPage:
        scan = Scan(window, text, limit)
        after: list[JsonValue] | None = None
        for _ in range(self._max_pages):
            body = query_body(
                window,
                service=service,
                min_severity=min_severity,
                pit_id=pit[0],
                search_after=after,
                size=self._page_size,
            )
            response = await request_json(self._http, BACKEND, "POST", "/_search", body=body)
            answer = expect_ok(response, BACKEND)
            hits, after = parse_page(answer, self._page_size)
            if isinstance(answer, dict) and isinstance(answer.get("pit_id"), str):
                pit[0] = parse_pit_id(answer)  # OpenSearch may return a newer id
            scan.feed(hits)
            if scan.decided or len(hits) < self._page_size:
                return scan.page(complete=True)
        _log.warning(
            "opensearch_scan_bound_reached", pages=self._max_pages, matches=len(scan.matches)
        )
        return scan.page(complete=False)

    async def _close(self, pit_id: str) -> None:
        """Delete the PIT; a failure is logged, never raised (it expires after `PIT_KEEP_ALIVE`)."""
        try:
            response = await request_json(
                self._http, BACKEND, "DELETE", "/_search/point_in_time", body={"pit_id": [pit_id]}
            )
            expect_ok(response, BACKEND)
        except BackendUnavailable:
            _log.warning("opensearch_pit_not_deleted")
