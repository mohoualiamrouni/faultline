"""OpenSearch log reader: keyword service filter, PIT pagination, the replay boundary rule, the
scan bound, millisecond resolution."""

import asyncio
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx2
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from faultline.domain.base import TimeWindow
from faultline.domain.errors import BackendUnavailable
from faultline.telemetry.live.http import client
from faultline.telemetry.live.opensearch import (
    OpenSearchReader,
    millis,
    millis_range,
    parse_page,
    query_body,
)
from faultline.telemetry.types import LogRecord

T0 = datetime(2026, 9, 27, 12, 0, tzinfo=UTC)


@dataclass
class Doc:
    ts: datetime
    service: str
    body: str
    severity: int = 9

    def source(self) -> Any:
        return {
            "@timestamp": self.ts.isoformat().replace("+00:00", "Z"),
            "body": self.body,
            "severity": {"text": "INFO", "number": self.severity},
            "resource": {"service.name": self.service},
        }


@dataclass
class FakeOpenSearch:
    """Enough of OpenSearch 3.7 for the reader: PIT open and delete, `_search` with a PIT, the
    `epoch_millis` range, the keyword term, sort by (millisecond, `_shard_doc`), `search_after`.
    `_shard_doc` is the insertion index, so ties within a millisecond come back in an order
    unrelated to replay's (service, body)."""

    docs: list[Doc]
    no_index: bool = False
    fail_delete: bool = False
    fail_search_at: int | None = None
    opened: list[str] = field(default_factory=list)
    deleted: list[str] = field(default_factory=list)
    bodies: list[Any] = field(default_factory=list)

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        path = request.url.path
        if path == "/otel-logs-*/_search/point_in_time" and request.method == "POST":
            if self.no_index:
                return httpx2.Response(404, json={"error": {"type": "index_not_found_exception"}})
            self.opened.append(f"pit-{len(self.opened)}")
            return httpx2.Response(200, json={"pit_id": self.opened[-1]})
        if path == "/_search/point_in_time" and request.method == "DELETE":
            if self.fail_delete:
                return httpx2.Response(500)
            self.deleted += json.loads(request.content)["pit_id"]
            return httpx2.Response(200, json={"pits": []})
        if path == "/_search" and request.method == "POST":
            if self.fail_search_at is not None and len(self.bodies) == self.fail_search_at:
                return httpx2.Response(503)
            body = json.loads(request.content)
            self.bodies.append(body)
            return httpx2.Response(200, json=self._search(body))
        return httpx2.Response(404)

    def _search(self, body: Any) -> Any:
        filters = body["query"]["bool"]["filter"]
        rng = filters[0]["range"]["@timestamp"]
        service = next(
            (f["term"]["resource.service.name.keyword"] for f in filters if "term" in f), None
        )
        rows = sorted(
            (millis(doc.ts), index, doc)
            for index, doc in enumerate(self.docs)
            if rng["gte"] <= millis(doc.ts) < rng["lt"]
            and (service is None or doc.service == service)
        )
        after = body.get("search_after")
        if after is not None:
            rows = [r for r in rows if (r[0], r[1]) > tuple(after)]
        page = rows[: body["size"]]
        hits = [{"_source": doc.source(), "sort": [ms, index]} for ms, index, doc in page]
        return {"pit_id": body["pit"]["id"], "hits": {"hits": hits}}


def _reader(server: FakeOpenSearch, page_size: int = 1000, max_pages: int = 20) -> OpenSearchReader:
    http = client("http://opensearch:9200", transport=httpx2.MockTransport(server.handle))
    return OpenSearchReader(http, page_size=page_size, max_pages=max_pages)


def _replay_rule(
    docs: list[Doc], window: TimeWindow, service: str | None, text: str | None, limit: int
) -> list[tuple[datetime, str, str]]:
    """What replay returns (DuckDB statement `_LOGS`): window, service, lowercased substring,
    ordered by (time, service, body), at most `limit`."""
    found = [
        (d.ts, d.service, d.body)
        for d in docs
        if window.start <= d.ts < window.end
        and (service is None or d.service == service)
        and (text is None or text.lower() in d.body.lower())
    ]
    return sorted(found)[:limit]


def _keys(records: tuple[LogRecord, ...]) -> list[tuple[datetime, str, str]]:
    return [(r.ts, r.service, r.body) for r in records]


def test_service_filter_is_an_exact_keyword_term() -> None:
    body = query_body(
        TimeWindow(start=T0, end=T0 + timedelta(minutes=1)),
        service="product-catalog",
        min_severity=None,
        pit_id="p",
    )
    filters: Any = body["query"]["bool"]["filter"]  # type: ignore[index, call-overload]
    assert {"term": {"resource.service.name.keyword": "product-catalog"}} in filters
    assert "resource.service.name" not in json.dumps(filters).replace(
        "resource.service.name.keyword", ""
    )


def test_sort_has_a_unique_tiebreaker() -> None:
    body = query_body(
        TimeWindow(start=T0, end=T0 + timedelta(minutes=1)),
        service=None,
        min_severity=None,
        pit_id="p",
    )
    assert body["sort"] == [{"@timestamp": {"order": "asc"}}, {"_shard_doc": {"order": "asc"}}]
    assert body["pit"] == {"id": "p", "keep_alive": "1m"}


def test_millis_range_covers_sub_millisecond_bounds() -> None:
    start = T0 + timedelta(microseconds=1500)
    end = T0 + timedelta(microseconds=2500)
    assert millis_range(TimeWindow(start=start, end=end)) == (millis(T0) + 1, millis(T0) + 3)
    exact = TimeWindow(start=T0, end=T0 + timedelta(milliseconds=2))
    assert millis_range(exact) == (millis(T0), millis(T0) + 2)


async def test_incident_lines_at_the_end_of_a_busy_window_are_found() -> None:
    """Audit, OpenSearch MAJOR 2: 5,000 noise lines first, the incident lines last."""
    noise = [Doc(T0 + timedelta(milliseconds=i), "frontend", f"GET / {i}") for i in range(5000)]
    incident = [
        Doc(
            T0 + timedelta(seconds=10, milliseconds=i),
            "product-catalog",
            f"Error: Product Catalog Fail {i}",
        )
        for i in range(3)
    ]
    server = FakeOpenSearch(noise + incident)
    window = TimeWindow(start=T0, end=T0 + timedelta(minutes=1))
    page = await _reader(server).search_logs(
        window, service=None, min_severity=None, text="catalog fail", limit=10
    )
    assert page.complete
    assert [r.body for r in page.records] == [d.body for d in incident]
    assert server.deleted == server.opened == ["pit-0"]


async def test_scan_bound_marks_the_page_incomplete() -> None:
    docs = [Doc(T0 + timedelta(milliseconds=i), "frontend", f"line {i}") for i in range(50)]
    server = FakeOpenSearch([*docs, Doc(T0 + timedelta(seconds=1), "frontend", "needle")])
    page = await _reader(server, page_size=10, max_pages=3).search_logs(
        TimeWindow(start=T0, end=T0 + timedelta(minutes=1)),
        service=None,
        min_severity=None,
        text="needle",
        limit=5,
    )
    assert not page.complete
    assert page.records == ()
    assert len(server.bodies) == 3
    assert server.deleted == ["pit-0"]


async def test_boundary_ties_are_decided_as_replay_decides_them() -> None:
    """Audit, OpenSearch MINOR: at the `limit` boundary, records in the same millisecond come in
    `_shard_doc` order; the reader keeps reading that millisecond and orders as replay does."""
    same_ms = T0 + timedelta(milliseconds=7)
    docs = [Doc(same_ms, "zeta", "z"), Doc(same_ms, "beta", "b"), Doc(same_ms, "alpha", "a")]
    docs.append(Doc(T0 + timedelta(milliseconds=8), "alpha", "later"))
    server = FakeOpenSearch(docs)
    window = TimeWindow(start=T0, end=T0 + timedelta(seconds=1))
    page = await _reader(server, page_size=1).search_logs(
        window, service=None, min_severity=None, text=None, limit=1
    )
    assert page.complete
    assert _keys(page.records) == _replay_rule(docs, window, None, None, 1)
    assert [r.service for r in page.records] == ["alpha"]
    assert len(server.bodies) == 4  # the three ties, then the record that ends the millisecond


async def test_no_log_index_is_an_empty_complete_page() -> None:
    page = await _reader(FakeOpenSearch([], no_index=True)).search_logs(
        TimeWindow(start=T0, end=T0 + timedelta(minutes=1)),
        service=None,
        min_severity=None,
        text=None,
        limit=5,
    )
    assert page.complete
    assert page.records == ()


async def test_pit_is_deleted_when_a_page_fails() -> None:
    docs = [Doc(T0 + timedelta(milliseconds=i), "frontend", f"line {i}") for i in range(30)]
    server = FakeOpenSearch(docs, fail_search_at=1)
    with pytest.raises(BackendUnavailable):
        await _reader(server, page_size=10).search_logs(
            TimeWindow(start=T0, end=T0 + timedelta(minutes=1)),
            service=None,
            min_severity=None,
            text=None,
            limit=100,
        )
    assert server.deleted == ["pit-0"]


async def test_a_failed_pit_delete_does_not_fail_the_read() -> None:
    server = FakeOpenSearch([Doc(T0, "frontend", "line")], fail_delete=True)
    page = await _reader(server).search_logs(
        TimeWindow(start=T0, end=T0 + timedelta(minutes=1)),
        service=None,
        min_severity=None,
        text=None,
        limit=5,
    )
    assert [r.body for r in page.records] == ["line"]


def test_malformed_sort_values_are_refused() -> None:
    hit = {"_source": Doc(T0, "frontend", "x").source(), "sort": ["1", 0]}
    with pytest.raises(BackendUnavailable):
        parse_page({"hits": {"hits": [hit]}})


async def test_lowercase_matches_duckdb_not_casefold() -> None:
    """Replay uses DuckDB `lower`: "ß" does not match "SS", as Python's `casefold` would."""
    server = FakeOpenSearch([Doc(T0, "frontend", "Straße gesperrt")])
    page = await _reader(server).search_logs(
        TimeWindow(start=T0, end=T0 + timedelta(minutes=1)),
        service=None,
        min_severity=None,
        text="STRASSE",
        limit=5,
    )
    assert page.records == ()


services = st.sampled_from(["alpha", "beta", "product-catalog"])
docs_strategy = st.lists(
    st.builds(
        Doc,
        ts=st.integers(0, 40).map(lambda us: T0 + timedelta(microseconds=us * 250)),
        service=services,
        body=st.sampled_from(["fail A", "fail b", "ok", "FAIL c", "x"]),
    ),
    max_size=40,
)


@settings(max_examples=150, deadline=None)
@given(
    docs=docs_strategy,
    start_us=st.integers(0, 5000),
    length_us=st.integers(0, 6000),
    service=st.none() | services,
    text=st.none() | st.sampled_from(["fail", "FAIL", "ok", "zzz"]),
    limit=st.integers(1, 12),
    page_size=st.integers(1, 7),
)
def test_live_reader_equals_the_replay_rule(
    docs: list[Doc],
    start_us: int,
    length_us: int,
    service: str | None,
    text: str | None,
    limit: int,
    page_size: int,
) -> None:
    """Parity property: with no scan bound hit, live returns exactly what replay would, for any
    ties, sub-millisecond windows and page sizes."""
    start = T0 + timedelta(microseconds=start_us)
    window = TimeWindow(start=start, end=start + timedelta(microseconds=length_us))
    page = asyncio.run(
        _reader(FakeOpenSearch(docs), page_size=page_size, max_pages=1000).search_logs(
            window, service=service, min_severity=None, text=text, limit=limit
        )
    )
    assert page.complete
    assert _keys(page.records) == _replay_rule(docs, window, service, text, limit)
