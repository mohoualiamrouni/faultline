"""Record a snapshot from the live backends (SPEC 5.5, M1 slice 7, ADR 0006).

`record_snapshot` reads one case's windows through the live readers and writes the snapshot
with `write_snapshot`:
- catalog series over the history window, from the same templates live tools read;
- whole traces with a span starting in the event window, read in `trace_chunk` pieces through
  the complete Jaeger search, kept by the snapshot's trace selection (`sampling`);
- log records of the event window, read in `log_chunk` pieces, each split again while it holds
  `LOG_CHUNK_LIMIT` records or more or the scan stops at its bound, so none is lost;
- the alerts Alertmanager holds that started in the event window, read first: the case's alert,
  the first one after T0 (`trigger_alert`), is written into `case.yaml`, and the service graph
  is read over its reference window (`telemetry.reference`, ADR 0010), the window the agent
  side derives from the alert alone;
- the changes that overlap the history window. `status.json` stays empty until `status.upstream`
  is real (the milestone allows it).

Text is stored as `stored_text` makes it: normalized, without invisible characters and redacted
with the current version, never cut. The tools clean text again when they read it, and cleaning
stored text gives the same result as cleaning the raw text (`test_exporter_text.py` checks it on
the redaction corpus and the recorded demo lines), so a replayed digest equals the live one.
Attribute keys are stored the same way; two keys equal after that keep the first in key order.

Guards, each a refusal with a reason rather than a silent gap:
- an alert must have started from T0 to the end of the incident window, and its reference window
  must end before the injection and every decoy (`store.case_extents`);
- the incident must have ended `settle` ago, so the last points have been pushed and indexed;
- the history window must lie on the catalog grid, so live and replay read the same points;
- Jaeger's memory store forgets its oldest traces when full (`MEMORY_MAX_TRACES`: 25,000 upstream,
  about 37 minutes at the 2026-10-11 load; 60,000 in the overlay, ADR 0006). It forgets in
  arrival order, so if the first trace chunk holds fewer than `min_trace_coverage` times the
  median chunk of the control window, the start of the window is gone and the snapshot is refused;
- the files must fit in `max_bytes` (100 MB until real recordings say otherwise), and each file
  the cap `load_snapshot` applies;
- reading stops after `deadline` (30 minutes), `MAX_LOG_SEARCHES` log reads or `MAX_ROWS` rows;
- a service, change target or graph name that redaction would change is not stored (`check_names`).
"""

import asyncio
import math
import statistics
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Final

from faultline.domain.base import TimeWindow
from faultline.domain.contracts import Alert
from faultline.domain.errors import BackendUnavailable, SnapshotError
from faultline.observability.logging import get_logger
from faultline.security.redaction import REDACTION_VERSION, Redactor, redactor
from faultline.security.sanitize import sanitize
from faultline.telemetry.live.alertmanager import AlertmanagerReader
from faultline.telemetry.live.backend import LiveBackend
from faultline.telemetry.metric_catalog import STEP, align, catalog_names
from faultline.telemetry.reference import investigable, reference_window
from faultline.telemetry.sampling import OK_TRACE_SAMPLE_PCT, select_traces
from faultline.telemetry.snapshot.format import SnapshotCase, SnapshotMeta, SnapshotWindows
from faultline.telemetry.snapshot.store import SnapshotContents, write_snapshot
from faultline.telemetry.types import (
    ChangeEvent,
    LogRecord,
    Series,
    SpanRecord,
    TopologyEdge,
    halves,
)

log = get_logger(__name__)

LOG_CHUNK_LIMIT: Final = 10_000  # records per log read; a chunk that reaches it is split
MAX_LOG_SEARCHES: Final = 5_000  # log reads per snapshot, splits included
MAX_ROWS: Final = 2_000_000  # spans or log records per snapshot, the load side's row cap
MIN_LOG_CHUNK: Final = timedelta(milliseconds=1)
_NO_CAP: Final = 1 << 62


@dataclass(frozen=True)
class ExportOptions:
    trace_chunk: timedelta = timedelta(minutes=1)
    log_chunk: timedelta = timedelta(minutes=1)
    min_trace_coverage: float = 0.5
    settle: timedelta = timedelta(seconds=30)
    max_bytes: int = 100 * 1024 * 1024
    deadline: timedelta = timedelta(minutes=30)

    def __post_init__(self) -> None:
        # NaN would pass both `<= 0` and `< minimum` tests and turn the guard off (review of
        # slice 7, finding 9).
        if not (math.isfinite(self.min_trace_coverage) and 0 <= self.min_trace_coverage <= 1):
            raise ValueError("min_trace_coverage must be a number from 0 to 1")


DEFAULT_OPTIONS: Final = ExportOptions()


def default_case(
    case_id: str,
    t0: datetime,
    incident_end: datetime,
    demo_version: str,
    scenario: Mapping[str, str] | None = None,
) -> SnapshotCase:
    """A case with the default windows (`SnapshotWindows.around`) and the history widened to the
    catalog grid, so its first and last points are ones Prometheus evaluates."""
    windows = SnapshotWindows.around(t0, incident_end)
    return SnapshotCase(
        case_id=case_id,
        demo_version=demo_version,
        t0=t0,
        windows=windows.model_copy(update={"history": align(windows.history, STEP)}),
        scenario=dict(scenario or {}),
    )


def stored_text(text: str, rules: Redactor) -> str:
    """Text as a snapshot stores it: `sanitize` without its length cap. Pure."""
    return sanitize(text, max_chars=_NO_CAP, rules=rules).text


def stored_attrs(attrs: Mapping[str, str], rules: Redactor) -> dict[str, str]:
    """An attribute map as a snapshot stores it: values redacted as the tools redact them (a
    sensitive key masks its whole value), keys and values through `stored_text`. Two keys equal
    after that keep the later one in key order, as `traces._attrs_json` does, so both modes show
    the same value (security review of slice 7, finding 4). Pure."""
    out: dict[str, str] = {}
    for key, value in sorted(attrs.items()):
        out[stored_text(key, rules)] = stored_text(rules.value(key, value), rules)
    return out


def stored_span(span: SpanRecord, rules: Redactor) -> SpanRecord:
    return span.model_copy(
        update={
            "operation": stored_text(span.operation, rules),
            "attrs": stored_attrs(span.attrs, rules),
        }
    )


def stored_log(record: LogRecord, rules: Redactor) -> LogRecord:
    return record.model_copy(
        update={
            "body": stored_text(record.body, rules),
            "attrs": stored_attrs(record.attrs, rules),
        }
    )


def stored_change(change: ChangeEvent, rules: Redactor) -> ChangeEvent:
    return change.model_copy(
        update={
            "description": stored_text(change.description, rules),
            "author": None if change.author is None else stored_text(change.author, rules),
        }
    )


def stored_alert(alert: Alert, rules: Redactor) -> Alert:
    return alert.model_copy(
        update={
            "name": stored_text(alert.name, rules) or "unnamed",
            "service": None if alert.service is None else stored_text(alert.service, rules),
            "labels": stored_attrs(alert.labels, rules),
            "annotations": stored_attrs(alert.annotations, rules),
        }
    )


def chunks(window: TimeWindow, size: timedelta) -> list[TimeWindow]:
    """The window cut into consecutive half-open pieces of `size`, the last one shorter. Pure."""
    pieces: list[TimeWindow] = []
    start = window.start
    while start < window.end:
        end = min(start + size, window.end)
        pieces.append(TimeWindow(start=start, end=end))
        start = end
    return pieces


def coverage(counts: list[int]) -> float | None:
    """The first chunk's trace count over the median count, or None when the median is 0. Pure."""
    median = statistics.median(counts) if counts else 0
    return counts[0] / median if median else None


def check_trace_coverage(control_counts: list[int], minimum: float) -> None:
    """Refuse a snapshot whose first trace chunk is thin against the control window's median:
    Jaeger's memory store has forgotten the start of the window (module docstring)."""
    if minimum <= 0:
        return
    ratio = coverage(control_counts)
    if ratio is None:
        raise SnapshotError("no trace in the control window; is Jaeger receiving traces?")
    if ratio < minimum:
        raise SnapshotError(
            f"the first trace chunk holds {ratio:.0%} of the control window's median chunk"
            f" (minimum {minimum:.0%}): Jaeger no longer holds the start of the window. Record"
            " sooner after the incident, or raise the demo's MEMORY_MAX_TRACES"
        )


async def export_traces(
    search: Callable[[TimeWindow], Awaitable[list[SpanRecord]]],
    windows: SnapshotWindows,
    chunk: timedelta,
) -> tuple[list[SpanRecord], list[int]]:
    """Whole kept traces with a span starting in the event window, and the number of distinct
    traces (before selection) starting in each chunk of the control window."""
    kept: dict[tuple[str, str], SpanRecord] = {}
    control_counts: list[int] = []
    events = windows.event_window
    for piece in chunks(events, chunk):
        found = await search(piece)
        if piece.end <= windows.control.end:
            starting = {s.trace_id for s in found if piece.start <= s.start_ts < piece.end}
            control_counts.append(len(starting))
        for span in select_traces(found):
            kept.setdefault((span.trace_id, span.span_id), span)
        if len(kept) > MAX_ROWS:
            raise BackendUnavailable(f"the trace export holds more than {MAX_ROWS} spans")
    # A trace found through a chunk has a span in that chunk's closed search range; keep only
    # traces with a span inside the event window itself.
    inside = {s.trace_id for s in kept.values() if events.start <= s.start_ts <= events.end}
    return [span for span in kept.values() if span.trace_id in inside], control_counts


async def export_logs(live: LiveBackend, window: TimeWindow, chunk: timedelta) -> list[LogRecord]:
    """Every log record of the window. A piece whose read may be cut (it reached the limit, or
    the scan bound) is split in two and read again."""
    records: list[LogRecord] = []
    pending = list(reversed(chunks(window, chunk)))
    searches = 0
    while pending:
        piece = pending.pop()
        searches += 1
        if searches > MAX_LOG_SEARCHES or len(records) > MAX_ROWS:
            raise BackendUnavailable(
                f"the log export needs more than {MAX_LOG_SEARCHES} reads or {MAX_ROWS} records"
            )
        page = await live.search_logs(piece, limit=LOG_CHUNK_LIMIT)
        if page.complete and len(page.records) < LOG_CHUNK_LIMIT:
            records.extend(page.records)
            continue
        if piece.end - piece.start <= MIN_LOG_CHUNK:
            raise BackendUnavailable(
                f"{LOG_CHUNK_LIMIT} or more log records within"
                f" {MIN_LOG_CHUNK.total_seconds() * 1000:g} ms; they cannot all be read"
            )
        pending.extend(reversed(halves(piece)))
    return records


async def export_series(live: LiveBackend, history: TimeWindow) -> list[Series]:
    series: list[Series] = []
    for metric in catalog_names():
        series.extend(await live.query_series(metric, history))
    return series


_Read = tuple[
    list[Series],
    list[SpanRecord],
    list[LogRecord],
    list[ChangeEvent],
    list[TopologyEdge],
    list[Alert],
    Alert,
]


def trigger_alert(alerts: Sequence[Alert], case: SnapshotCase) -> Alert:
    """The alert that starts the case's investigation (ADR 0010): the first one, the watchdog
    aside, that started from T0 to the end of the incident window. Refused when none did: nothing
    would start an investigation."""
    started = [
        alert
        for alert in investigable(alerts)
        if case.t0 <= alert.starts_at <= case.windows.incident.end
    ]
    if not started:
        raise SnapshotError(
            "no alert started from T0 to the end of the incident window: nothing starts an"
            " investigation"
        )
    return started[0]


async def _read(
    live: LiveBackend,
    alertmanager: AlertmanagerReader,
    case: SnapshotCase,
    options: ExportOptions,
) -> _Read:
    windows = case.windows
    # Alerts first: the case's alert sets the service graph's window, and Alertmanager stops
    # answering with an alert some time after it resolves.
    alerts = await alertmanager.alerts(windows.event_window)
    trigger = trigger_alert(alerts, case)
    spans, control_counts = await export_traces(live.jaeger.search, windows, options.trace_chunk)
    log.info("snapshot.record.traces", spans=len(spans), control_counts=control_counts)
    check_trace_coverage(control_counts, options.min_trace_coverage)
    series = await export_series(live, windows.history)
    logs = await export_logs(live, windows.event_window, options.log_chunk)
    changes = await live.list_changes(windows.history)
    topology = await live.topology(reference_window(trigger.starts_at))
    return series, spans, logs, changes, topology, alerts, trigger


def check_names(
    series: list[Series],
    spans: list[SpanRecord],
    logs: list[LogRecord],
    changes: list[ChangeEvent],
    topology: list[TopologyEdge],
    rules: Redactor,
) -> None:
    """Refuse a snapshot that would store a name redaction would change: service names, change
    targets and graph nodes are stored as read (they are filter keys, and parity needs them
    unchanged), so one that holds a secret or an address must not be written (security review of
    slice 7, finding 5). Telemetry names in the demo are plain; the count is reported, not the
    names. Pure."""
    names = {entry.service for entry in series}
    names |= {span.service for span in spans} | {record.service for record in logs}
    names |= {change.target for change in changes}
    names |= {change.service for change in changes if change.service is not None}
    names |= {edge.caller for edge in topology} | {edge.callee for edge in topology}
    changed = sum(stored_text(name, rules) != name for name in names)
    if changed:
        raise SnapshotError(
            f"{changed} service, target or graph name(s) hold text redaction would mask;"
            " such a snapshot is not written"
        )


async def record_snapshot(
    live: LiveBackend,
    alertmanager: AlertmanagerReader,
    case: SnapshotCase,
    cases_dir: Path,
    *,
    now: datetime,
    options: ExportOptions = DEFAULT_OPTIONS,
    faultline_commit: str | None = None,
) -> SnapshotMeta:
    """Read the case's windows from the live backends and write the snapshot, naming the commit
    of the recording code in `meta.json`."""
    windows = case.windows
    if windows.incident.end > now - options.settle:
        raise SnapshotError(
            f"the incident window ends less than {options.settle.total_seconds():g} s ago or in"
            " the future; wait until the last points are pushed and indexed"
        )
    if align(windows.history, STEP) != windows.history:
        raise SnapshotError("the history window must start and end on the catalog step")
    rules = redactor(REDACTION_VERSION)
    log.info("snapshot.record.start", case_id=case.case_id)
    try:
        async with asyncio.timeout(options.deadline.total_seconds()):
            read = await _read(live, alertmanager, case, options)
    except TimeoutError as error:
        raise SnapshotError(
            f"reading the windows took more than {options.deadline.total_seconds():g} s"
        ) from error
    series, spans, logs, changes, topology, alerts, trigger = read
    case = SnapshotCase.model_validate({**case.model_dump(), "trigger_alert": trigger.fingerprint})
    log.info("snapshot.record.read", case_id=case.case_id, series=len(series), spans=len(spans),
             logs=len(logs), changes=len(changes), edges=len(topology),
             alerts=len(alerts))  # fmt: skip
    check_names(series, spans, logs, changes, topology, rules)

    contents = SnapshotContents(
        case=case,
        series=series,
        spans=[stored_span(span, rules) for span in spans],
        logs=[stored_log(record, rules) for record in logs],
        alerts=[stored_alert(alert, rules) for alert in alerts],
        changes=[stored_change(change, rules) for change in changes],
        topology=topology,
    )
    meta = write_snapshot(
        cases_dir,
        contents,
        recorded_at=now,
        redaction_version=rules.version,
        ok_trace_sample_pct=OK_TRACE_SAMPLE_PCT,
        max_bytes=options.max_bytes,
        faultline_commit=faultline_commit,
    )
    log.info("snapshot.record.done", case_id=case.case_id)
    return meta
