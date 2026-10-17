"""Is the demo's telemetry flowing? `make demo-check` (owner's decision 3, M1 slice 6), the base of
M2's observability gate.

Jaeger stored no trace from M0 to 2026-10-10 and nothing said so; the flag watcher stopped without
a trace when the machine restarted. Each check reads a backend through Faultline's own live
clients and fails on missing or stale data:
- span metrics: the newest sample is at most `FRESH` old, and consecutive samples of every series
  are at most `MAX_GAP` apart (15 s flush, 18.0 s the largest gap measured in slice 6);
- traces: Jaeger has a span of `TRACE_SERVICE` that started within `FRESH`;
- logs: the `otel-logs-*` count grows over `LOG_GROWTH_WAIT`, and the collector refused no log
  record since it started (`otelcol_exporter_send_failed_log_records_total{exporter="opensearch"}`,
  absent until the first failure; it counts the whole bulk batch of a refused record);
- flagd: the sync service returns flag definitions and the event stream opens;
- flag watcher: its container is running and healthy (heartbeat younger than 90 s).

`faultline backends continuity` checks a past window instead: the raw series the metric catalog
reads (span metrics every 15 s, container metrics every 10 s) have no hole longer than
`CONTINUITY_MAX_GAP`, three catalog steps. The M1 acceptance run checks the history before T0 and
the whole recording window, so a machine that slept stops the run (owner, 2026-10-17).

Verdicts are pure functions of what was read; `gather` and `continuity` do the reading.
"""

import asyncio
import contextlib
import itertools
import math
import subprocess
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final

from pydantic import JsonValue

from faultline.config.settings import Settings
from faultline.domain.base import TimeWindow
from faultline.domain.errors import BackendUnavailable, TimestampError
from faultline.security.sanitize import sanitize
from faultline.telemetry.live.flagd import FlagdClient
from faultline.telemetry.live.flagd_sync import FlagdSyncClient
from faultline.telemetry.live.http import client, expect_ok, request_json
from faultline.telemetry.live.jaeger import JaegerReader
from faultline.telemetry.live.prometheus import Matrix, parse_matrix
from faultline.telemetry.metric_catalog import STEP
from faultline.telemetry.timeparse import from_iso8601, to_rfc3339

FRESH: Final = timedelta(minutes=2)
MAX_GAP: Final = timedelta(seconds=18)
TRACE_SERVICE: Final = "frontend"
LOG_GROWTH_WAIT: Final = timedelta(seconds=10)
STREAM_OPEN_TIMEOUT_S: Final = 5.0
DOCKER_TIMEOUT_S: Final = 10.0
SPAN_METRICS_QUERY: Final = (
    'traces_span_metrics_calls_total{span_kind="SPAN_KIND_SERVER"}'
    f"[{int(FRESH.total_seconds())}s]"
)
# The collector pushes its own metrics over OTLP, so a restarted collector's last values stay
# visible for Prometheus's 5 minute lookback (no staleness marker), under the same instance label
# (seen on 2026-10-11: a refused count of 7 outlived `docker restart`). Only samples written after
# the container started count.
_UPTIME: Final = 'otelcol_process_uptime_seconds_total{job="otelcol-contrib"}'
_REFUSED: Final = 'otelcol_exporter_send_failed_log_records_total{exporter="opensearch"}'
# Continuity of the series the metric catalog reads (owner's decision of 2026-10-17, M1
# acceptance run): no hole of more than three catalog steps over the history and the incident.
# A machine that slept or a VM that was paused leaves one in every series.
CONTINUITY_MAX_GAP: Final = 3 * STEP
CONTINUITY_CHUNK: Final = timedelta(minutes=15)
CONTINUITY_SERIES: Final = (
    ("span metrics", 'traces_span_metrics_calls_total{span_kind="SPAN_KIND_SERVER"}'),
    ("container metrics", "container_memory_usage_total_bytes"),
)


def current_collector_queries(started: datetime) -> tuple[str, str]:
    """(series the running collector has pushed since it started, log records it refused). Pure."""
    after = f"{started.timestamp():.3f}"
    return (
        f"count(timestamp({_UPTIME}) > {after})",
        f"sum({_REFUSED} and (timestamp({_REFUSED}) > {after}))",
    )


@dataclass(frozen=True)
class Check:
    name: str
    ok: bool
    detail: str
    # False when waiting cannot fix a failure (a refused record stays counted): stop retrying.
    transient: bool = True


DETAIL_MAX_CHARS: Final = 200


def line(check: Check) -> str:
    """One terminal line for a check. A detail can carry text a backend chose (an error type, a
    stream code): sanitized, one line, capped (security review of the decisions, finding 3)."""
    detail = sanitize(check.detail, max_chars=DETAIL_MAX_CHARS).text
    detail = " ".join(detail.split())
    return f"{'ok  ' if check.ok else 'FAIL'}  {check.name}: {detail}"


# Verdicts (pure)


def span_metrics_verdict(matrix: Matrix, now: datetime) -> Check:
    name = "span metrics"
    stamps = [ts for _, points in matrix for ts, _ in points]
    if not stamps:
        return Check(name, False, f"no sample in the last {FRESH}")
    age = now - max(stamps)
    gaps = [
        later - earlier
        for _, points in matrix
        for (earlier, _), (later, _) in itertools.pairwise(points)
    ]
    if not gaps:
        return Check(name, False, "fewer than two samples per series so far")
    worst = max(gaps)
    detail = (
        f"newest sample {age.total_seconds():.0f} s old, largest gap "
        f"{worst.total_seconds():.1f} s over {len(matrix)} series"
    )
    return Check(name, age <= FRESH and worst <= MAX_GAP, detail)


def traces_verdict(newest_start: datetime | None, now: datetime) -> Check:
    name = "traces"
    if newest_start is None:
        return Check(name, False, f"no {TRACE_SERVICE} span in Jaeger in the last {FRESH}")
    age = now - newest_start
    return Check(name, age <= FRESH, f"newest {TRACE_SERVICE} span {age.total_seconds():.0f} s old")


def log_growth_verdict(before: int, after: int) -> Check:
    return Check(
        "logs indexed",
        after > before,
        f"otel-logs-* went from {before} to {after} documents in {LOG_GROWTH_WAIT}",
    )


def refused_logs_verdict(refused: float | None) -> Check:
    """`refused` is None while the current collector has not pushed its own metrics yet."""
    if refused is None:
        return Check("logs refused", False, "the collector's own metrics are not in Prometheus yet")
    return Check(
        "logs refused",
        refused == 0,
        f"{refused:.0f} log records refused by OpenSearch since the collector started",
        transient=False,
    )


def flagd_verdict(definitions: int, stream_opened: bool) -> Check:
    return Check(
        "flagd",
        definitions > 0 and stream_opened,
        f"{definitions} flag definitions; event stream {'open' if stream_opened else 'not open'}",
    )


def watcher_verdict(status: str | None) -> Check:
    """`status` as `docker ps` prints it, or None when no container runs."""
    if status is None:
        return Check("flag watcher", False, "no running container")
    return Check("flag watcher", "(healthy)" in status, status)


def continuity_verdict(name: str, matrix: Matrix, window: TimeWindow, max_gap: timedelta) -> Check:
    """No hole longer than `max_gap` in one family of raw series over `window`.

    A hole is the time between two consecutive samples of one series, or between an edge of the
    window and the family's first or last sample: a paused VM or a stopped collector leaves one
    in every series. A series that starts or stops inside the window (a new error status) is
    not a hole."""
    stamps = sorted({ts for _, points in matrix for ts, _ in points})
    if not stamps:
        return Check(name, False, f"no sample from {_hms(window.start)} to {_hms(window.end)} UTC")
    holes = [(window.start, stamps[0]), (stamps[-1], window.end)]
    holes += [
        (earlier, later)
        for _, points in matrix
        for (earlier, _), (later, _) in itertools.pairwise(points)
    ]
    start, end = max(holes, key=lambda hole: hole[1] - hole[0])
    worst = end - start
    detail = (
        f"largest hole {worst.total_seconds():.1f} s, {_hms(start)} to {_hms(end)} UTC, over"
        f" {len(matrix)} series (at most {max_gap.total_seconds():.0f} s)"
    )
    return Check(name, worst <= max_gap, detail)


def merge_chunks(chunks: list[Matrix]) -> Matrix:
    """One matrix from several reads of consecutive ranges: points of the same series joined in
    time order, a point read twice kept once."""
    merged: dict[tuple[tuple[str, str], ...], dict[datetime, float]] = {}
    for matrix in chunks:
        for labels, points in matrix:
            merged.setdefault(tuple(sorted(labels.items())), {}).update(points)
    return [(dict(key), sorted(points.items())) for key, points in sorted(merged.items())]


def chunk_ends(window: TimeWindow, chunk: timedelta) -> list[datetime]:
    """The evaluation times of reads of at most `chunk` that cover `window` once."""
    ends = []
    end = window.start + chunk
    while end < window.end:
        ends.append(end)
        end += chunk
    return [*ends, window.end]


def _hms(moment: datetime) -> str:
    return moment.strftime("%H:%M:%S")


# Parsing (pure)


def parse_vector_sum(body: JsonValue) -> float:
    """The value of a `sum(...)` instant query; an empty vector is 0 (the series is absent)."""
    data = body.get("data") if isinstance(body, dict) else None
    result = data.get("result") if isinstance(data, dict) else None
    if not isinstance(result, list):
        raise BackendUnavailable("prometheus answer is not a vector")
    if not result:
        return 0.0
    first = result[0]
    value = first.get("value") if isinstance(first, dict) else None
    if not (isinstance(value, list) and len(value) == 2 and isinstance(value[1], str)):
        raise BackendUnavailable("prometheus answer has a malformed sample")
    try:
        return float(value[1])
    except ValueError as error:
        raise BackendUnavailable("prometheus answer has a malformed sample") from error


def parse_count(body: JsonValue) -> int:
    count = body.get("count") if isinstance(body, dict) else None
    if not isinstance(count, int) or isinstance(count, bool):
        raise BackendUnavailable("opensearch _count answer has no count")
    return count


# Gathering (I/O)


def compose_started_at(project: str, service: str) -> datetime | None:
    """When a compose service's running container started, or None."""
    try:
        listed = subprocess.run(  # noqa: S603 (fixed argv; project and service are CLI options)
            [  # noqa: S607
                "docker", "ps", "--quiet",
                "--filter", f"label=com.docker.compose.project={project}",
                "--filter", f"label=com.docker.compose.service={service}",
            ],
            capture_output=True, text=True, timeout=DOCKER_TIMEOUT_S, check=False,
        )  # fmt: skip
        ids = listed.stdout.split()
        if listed.returncode != 0 or not ids:
            return None
        inspected = subprocess.run(  # noqa: S603 (an id docker just printed)
            ["docker", "inspect", "--format", "{{.State.StartedAt}}", ids[0]],  # noqa: S607
            capture_output=True, text=True, timeout=DOCKER_TIMEOUT_S, check=False,
        )  # fmt: skip
    except (OSError, subprocess.TimeoutExpired):
        return None
    if inspected.returncode != 0:
        return None
    try:
        return from_iso8601(inspected.stdout.strip())
    except TimestampError:
        return None


def compose_status(project: str, service: str) -> str | None:
    """The `docker ps` status of a compose service's running container, or None."""
    try:
        result = subprocess.run(  # noqa: S603 (fixed argv; project and service are CLI options)
            [  # noqa: S607
                "docker", "ps",
                "--filter", f"label=com.docker.compose.project={project}",
                "--filter", f"label=com.docker.compose.service={service}",
                "--format", "{{.Status}}",
            ],
            capture_output=True, text=True, timeout=DOCKER_TIMEOUT_S, check=False,
        )  # fmt: skip
    except (OSError, subprocess.TimeoutExpired) as error:
        return f"docker ps did not run ({type(error).__name__})"
    if result.returncode != 0:
        # Not "no container": the daemon itself did not answer (shown, and never "healthy").
        return f"docker ps failed with exit code {result.returncode}"
    lines = result.stdout.strip().splitlines()
    return lines[0] if lines else None


async def _prometheus(
    settings: Settings, now: datetime, collector_started: datetime | None
) -> list[Check]:
    async with client(str(settings.prometheus_url)) as http:

        async def instant(query: str) -> JsonValue:
            answer = await request_json(
                http, "prometheus", "GET", "/api/v1/query", params={"query": query}
            )
            return expect_ok(answer, "prometheus")

        matrix, _ = parse_matrix(await instant(SPAN_METRICS_QUERY))
        refused: float | None = None
        if collector_started is not None:
            seen, refused_query = current_collector_queries(collector_started)
            if parse_vector_sum(await instant(seen)) > 0:
                refused = parse_vector_sum(await instant(refused_query))
        return [span_metrics_verdict(matrix, now), refused_logs_verdict(refused)]


async def _jaeger(settings: Settings, now: datetime) -> Check:
    async with client(str(settings.jaeger_url)) as http:
        spans = await JaegerReader(http).find_spans(
            TimeWindow(start=now - FRESH, end=now),
            service=TRACE_SERVICE,
            errors_only=False,
            limit=1000,
        )
    return traces_verdict(max((s.start_ts for s in spans), default=None), now)


async def _opensearch(settings: Settings) -> Check:
    async with client(str(settings.opensearch_url)) as http:

        async def count() -> int:
            answer = await request_json(http, "opensearch", "GET", "/otel-logs-*/_count")
            return parse_count(expect_ok(answer, "opensearch"))

        before = await count()
        await asyncio.sleep(LOG_GROWTH_WAIT.total_seconds())
        return log_growth_verdict(before, await count())


async def _flagd(settings: Settings) -> Check:
    sync = FlagdSyncClient(settings.flagd_sync_address)
    try:
        definitions = len(await sync.fetch_all())
    finally:
        await sync.close()
    opened = False
    async with client(str(settings.flagd_url)) as http:
        events = FlagdClient(http).events()
        try:
            await asyncio.wait_for(anext(events), STREAM_OPEN_TIMEOUT_S)
            opened = True
        except (BackendUnavailable, TimeoutError, StopAsyncIteration):
            opened = False
        finally:
            with contextlib.suppress(BackendUnavailable):
                await events.aclose()
    return flagd_verdict(definitions, opened)


async def _guarded(name: str, run: Callable[[], Awaitable[list[Check] | Check]]) -> list[Check]:
    """A backend that cannot be read fails its check with the reason; it never stops the run."""
    try:
        result = await run()
    except BackendUnavailable as error:
        return [Check(name, False, str(error))]
    except (TimeoutError, OSError) as error:  # one backend must not stop the whole report
        return [Check(name, False, f"{type(error).__name__} while reading")]
    return result if isinstance(result, list) else [result]


async def gather(
    settings: Settings,
    clock: Callable[[], datetime],
    watcher_status: Callable[[], str | None],
    collector_started: Callable[[], datetime | None],
) -> list[Check]:
    now = clock()
    started = collector_started()
    groups = await asyncio.gather(
        _guarded("prometheus", lambda: _prometheus(settings, now, started)),
        _guarded("traces", lambda: _jaeger(settings, now)),
        _guarded("logs indexed", lambda: _opensearch(settings)),
        _guarded("flagd", lambda: _flagd(settings)),
    )
    return [check for group in groups for check in group] + [watcher_verdict(watcher_status())]


async def continuity(
    settings: Settings, window: TimeWindow, max_gap: timedelta = CONTINUITY_MAX_GAP
) -> list[Check]:
    """`faultline backends continuity`: judge each family of the catalog's source series over
    `window`, read as raw samples in `CONTINUITY_CHUNK` pieces (one answer for 2 h of span
    metrics could pass the client's size cap)."""
    checks = []
    async with client(str(settings.prometheus_url)) as http:
        for name, selector in CONTINUITY_SERIES:
            chunks = []
            for end in chunk_ends(window, CONTINUITY_CHUNK):
                seconds = math.ceil(
                    (end - max(window.start, end - CONTINUITY_CHUNK)).total_seconds()
                )
                answer = await request_json(
                    http,
                    "prometheus",
                    "GET",
                    "/api/v1/query",
                    params={"query": f"{selector}[{seconds}s]", "time": to_rfc3339(end)},
                )
                matrix, _ = parse_matrix(expect_ok(answer, "prometheus"))
                chunks.append(matrix)
            checks.append(continuity_verdict(name, merge_chunks(chunks), window, max_gap))
    return checks
