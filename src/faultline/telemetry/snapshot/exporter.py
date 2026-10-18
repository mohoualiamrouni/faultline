"""Record a snapshot from the live backends (SPEC 5.5, M1 slice 7, ADR 0006).

`record_snapshot` reads the data around the case's alert through the live readers and writes
the snapshot with `write_snapshot`. Every extent comes from the alert, never from the case's
windows (`telemetry.reference`, ADR 0010):
- the alerts Alertmanager holds, read first: the case's alert, the first incident alert after T0
  (`trigger_alert`), is written into `case.yaml`, and the alerts that started in the events'
  range are kept;
- catalog series from 2 h 15 min before the alert to 5 minutes after it, from the same templates
  live tools read;
- whole traces with a span starting in the events' range (47 minutes before the alert to
  5 minutes after it), read in `trace_chunk` pieces through the complete Jaeger search, kept by
  the snapshot's trace selection (`sampling`);
- log records of the events' range, read in `log_chunk` pieces, each split again while it holds
  `LOG_CHUNK_LIMIT` records or more or the scan stops at its bound, so none is lost;
- the service graph over the alert's reference window, the window the agent side derives from
  the alert alone;
- the changes that ended inside the series' window and were observed by its end, as the feed
  stood at the replay's "now". `status.json` stays empty until `status.upstream` is real (the
  milestone allows it).

Text is stored as `stored_text` makes it: normalized, without invisible characters and redacted
with the current version, never cut. The tools clean text again when they read it, and cleaning
stored text gives the same result as cleaning the raw text (`test_exporter_text.py` checks it on
the redaction corpus and the recorded demo lines), so a replayed digest equals the live one.
Attribute keys are stored the same way; two keys equal after that keep the first in key order.

Guards, each a refusal with a reason rather than a silent gap:
- an incident alert must have started from T0 to the end of the incident window, and the case
  must fit its extents (`store.case_extents`): the alert's reference window ends before T0, and
  the data ends before the incident does;
- the data must have ended `settle` ago, so its last points have been pushed and indexed;
- series points lie on the catalog grid, as the anchor puts every extent on it, so live and
  replay read the same points;
- Jaeger's memory store forgets its oldest traces when full (`MEMORY_MAX_TRACES`: 25,000 upstream,
  about 37 minutes at the 2026-10-11 load; 60,000 in the overlay, ADR 0006). It forgets in
  arrival order, so if the first trace chunk holds fewer than `min_trace_coverage` times the
  median chunk of the control window, the start of the window is gone and the snapshot is refused;
- the files must fit in `max_bytes` (100 MB until real recordings say otherwise), and each file
  the cap `load_snapshot` applies;
- reading stops after `deadline` (30 minutes), `MAX_LOG_SEARCHES` log reads or `MAX_ROWS` rows;
- a service, change target or graph name that redaction would change is not stored (`check_names`).
A case refused by the rules of ADR 0010 is logged and appended to `REFUSALS_FILE`, with its reason
and how late its alert came (`journal_refusal`).
"""

import asyncio
import json
import math
import statistics
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Final

from faultline.domain.base import TimeWindow
from faultline.domain.contracts import Alert
from faultline.domain.errors import BackendUnavailable, CaseRefused, SnapshotError
from faultline.observability.logging import get_logger
from faultline.security.redaction import REDACTION_VERSION, Redactor, redactor
from faultline.security.sanitize import sanitize
from faultline.telemetry.live.alertmanager import AlertmanagerReader
from faultline.telemetry.live.backend import LiveBackend
from faultline.telemetry.metric_catalog import STEP, align, catalog_names
from faultline.telemetry.reference import (
    INCIDENT_ALERTS,
    METRICS_LEAD,
    data_windows,
    investigable,
    reference_window,
)
from faultline.telemetry.sampling import OK_TRACE_SAMPLE_PCT, select_traces
from faultline.telemetry.snapshot.format import (
    HostSwap,
    SnapshotCase,
    SnapshotMeta,
    SnapshotWindows,
)
from faultline.telemetry.snapshot.host import HostSample, swap_over
from faultline.telemetry.snapshot.store import SnapshotContents, case_extents, write_snapshot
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
REFUSALS_FILE: Final = "refused.jsonl"  # in the cases directory: one line per refused case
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
    events: TimeWindow,
    quiet_end: datetime,
    chunk: timedelta,
) -> tuple[list[SpanRecord], list[int]]:
    """Whole kept traces with a span starting in the events, and the number of distinct traces
    (before selection) starting in each chunk that ends by `quiet_end`, before the fault: the
    first of them is the oldest, which Jaeger forgets first."""
    kept: dict[tuple[str, str], SpanRecord] = {}
    quiet_counts: list[int] = []
    for piece in chunks(events, chunk):
        found = await search(piece)
        if piece.end <= quiet_end:
            starting = {s.trace_id for s in found if piece.start <= s.start_ts < piece.end}
            quiet_counts.append(len(starting))
        for span in select_traces(found):
            kept.setdefault((span.trace_id, span.span_id), span)
        if len(kept) > MAX_ROWS:
            raise BackendUnavailable(f"the trace export holds more than {MAX_ROWS} spans")
    # A trace found through a chunk has a span in that chunk's closed search range; keep only
    # traces with a span inside the event window itself.
    inside = {s.trace_id for s in kept.values() if events.start <= s.start_ts <= events.end}
    return [span for span in kept.values() if span.trace_id in inside], quiet_counts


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
    SnapshotCase,
]


def trigger_alert(alerts: Sequence[Alert], case: SnapshotCase) -> Alert:
    """The alert that starts the case's investigation (ADR 0010): the first one of Faultline's
    incident rules that started from T0 to the end of the incident window. Refused when none
    did: nothing would start an investigation. Whatever its service, it is not checked against
    the label: that would select cases on the answer (evaluation review, 2026-10-17)."""
    started = [
        alert
        for alert in investigable(alerts)
        if alert.name in INCIDENT_ALERTS and case.t0 <= alert.starts_at <= case.windows.incident.end
    ]
    if not started:
        raise CaseRefused(
            "no_incident_alert",
            "no alert started from T0 to the end of the incident window: nothing starts an"
            " investigation",
        )
    return started[0]


def journal_refusal(
    cases_dir: Path, case: SnapshotCase, refused: CaseRefused, now: datetime
) -> None:
    """Log a refused case and append it to `REFUSALS_FILE` in the cases directory, with its
    reason code and how late its alert came: a refusal decides which faults reach the dataset,
    so it is counted, never dropped in silence (owner, 2026-10-18)."""
    start = refused.alert_start
    delay = None if start is None else (start - case.t0).total_seconds()
    log.warning(
        "snapshot.record.refused", case_id=case.case_id, reason=refused.reason, alert_delay_s=delay
    )
    entry = {
        "at": now.isoformat(),
        "case_id": case.case_id,
        "reason": refused.reason,
        "message": str(refused),
        "t0": case.t0.isoformat(),
        "incident_end": case.windows.incident.end.isoformat(),
        "alert_start": None if start is None else start.isoformat(),
        "alert_delay_s": delay,
        "scenario": case.scenario,
    }
    try:
        cases_dir.mkdir(parents=True, exist_ok=True)
        with (cases_dir / REFUSALS_FILE).open("a", encoding="utf-8") as journal:
            journal.write(json.dumps(entry, sort_keys=True) + "\n")
    except OSError as error:
        log.error(
            "snapshot.record.refusal_not_journaled", case_id=case.case_id,
            error=type(error).__name__,
        )  # fmt: skip


async def _read(
    live: LiveBackend,
    alertmanager: AlertmanagerReader,
    case: SnapshotCase,
    now: datetime,
    options: ExportOptions,
) -> _Read:
    windows = case.windows
    # Alerts first: the case's alert anchors every extent (ADR 0010), and Alertmanager stops
    # answering with an alert some time after it resolves.
    seen = await alertmanager.alerts(TimeWindow(start=case.t0 - METRICS_LEAD, end=now))
    trigger = trigger_alert(seen, case)
    metrics, events = data_windows(trigger.starts_at)
    if events.end > now - options.settle:
        raise SnapshotError(
            f"the data ends 5 minutes after the case's alert, at {events.end.isoformat()}; record"
            f" at least {options.settle.total_seconds():g} s after that, once its last points are"
            " pushed and indexed"
        )
    anchored = SnapshotCase.model_validate(
        {
            **case.model_dump(),
            "trigger_alert": {"fingerprint": trigger.fingerprint, "starts_at": trigger.starts_at},
            "windows": {**windows.model_dump(), "history": metrics.model_dump()},
        }
    )
    case_extents(anchored, [trigger])  # refuse now, not after minutes of reading
    spans, quiet_counts = await export_traces(
        live.jaeger.search, events, windows.control.end, options.trace_chunk
    )
    log.info("snapshot.record.traces", spans=len(spans), quiet_counts=quiet_counts)
    check_trace_coverage(quiet_counts, options.min_trace_coverage)
    series = await export_series(live, metrics)
    logs = await export_logs(live, events, options.log_chunk)
    # As an agent at "now" sees the feed: no change that ended, or was observed, later
    # (evaluation review, 2026-10-17: a source that logs late would show its change too early).
    changes = [
        c
        for c in await live.list_changes(metrics)
        if c.ts_latest <= metrics.end and c.observed_at <= metrics.end
    ]
    topology = await live.topology(reference_window(trigger.starts_at))
    alerts = [alert for alert in seen if events.start <= alert.starts_at <= events.end]
    return series, spans, logs, changes, topology, alerts, anchored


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
    alert_rules_sha256: str | None = None,
    host_samples: Sequence[HostSample] | None = None,
) -> SnapshotMeta:
    """Read the windows the case's alert anchors from the live backends and write the snapshot,
    naming the commit of the recording code and the alert rules in `meta.json`, with the host's
    swap activity over the case's windows when `host_samples` were given."""
    rules = redactor(REDACTION_VERSION)
    log.info("snapshot.record.start", case_id=case.case_id)
    try:
        async with asyncio.timeout(options.deadline.total_seconds()):
            read = await _read(live, alertmanager, case, now, options)
    except TimeoutError as error:
        raise SnapshotError(
            f"reading the windows took more than {options.deadline.total_seconds():g} s"
        ) from error
    except CaseRefused as refused:
        journal_refusal(cases_dir, case, refused, now)
        raise
    series, spans, logs, changes, topology, alerts, case = read
    log.info("snapshot.record.read", case_id=case.case_id, series=len(series), spans=len(spans),
             logs=len(logs), changes=len(changes), edges=len(topology),
             alerts=len(alerts))  # fmt: skip
    check_names(series, spans, logs, changes, topology, rules)
    swapped = None if host_samples is None else host_swap(host_samples, case)
    if swapped is not None:
        log.info("snapshot.record.host_swap", case_id=case.case_id, **swapped.model_dump())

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
        alert_rules_sha256=alert_rules_sha256,
        host_swap=swapped,
    )
    log.info("snapshot.record.done", case_id=case.case_id)
    return meta


def host_swap(samples: Sequence[HostSample], case: SnapshotCase) -> HostSwap:
    """The host's swap activity over the case's reference window and over its incident window,
    cut at the data's end (the format's rule for an incident that outlasts the data). Pure."""
    if case.trigger_alert is None:
        raise SnapshotError("the host's swap activity needs the case's alert")
    start = case.trigger_alert.starts_at
    _, events = data_windows(start)
    incident = case.windows.incident
    cut = TimeWindow(start=incident.start, end=min(incident.end, events.end))
    return swap_over(samples, reference_window(start), cut)
