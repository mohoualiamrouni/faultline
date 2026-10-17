"""Log tools (SPEC 6.4.1): `logs.templates`, `logs.new_templates`, `logs.search`.

Every body is redacted and cleaned with the call's redaction version before it is stored in the
full result, and appears in a digest only as a JSON string inside a data block (`untrusted`).
Templates come from Drain3 over the cleaned lines sorted by (time, sha256 of the body), so they do
not depend on backend order. At most `MAX_LINES` lines are read per window; the digest says when
that cap was reached.
"""

import hashlib
from collections import Counter
from collections.abc import Sequence
from typing import Final

from pydantic import JsonValue

from faultline.domain.base import TimeWindow
from faultline.domain.calls import LogsNewTemplates, LogsSearch, LogsTemplates
from faultline.security.redaction import Redactor
from faultline.telemetry.backend import TelemetryBackend
from faultline.telemetry.types import LogPage, LogRecord
from faultline.tools import digests as fmt
from faultline.tools import untrusted
from faultline.tools.digests import Digest
from faultline.tools.registry import Bounds, JsonObject, ToolContext
from faultline.tools.templates import mine
from faultline.tools.windows import cover

MAX_LINES: Final = 1000
EXAMPLES: Final = 2


def _lines(records: Sequence[LogRecord], rules: Redactor) -> list[JsonObject]:
    """Cleaned lines in canonical order: time, then the hash of the cleaned body."""
    cleaned: list[JsonObject] = [
        {
            "ts": record.ts.isoformat(),
            "service": fmt.clean_name(record.service, rules),
            "severity": record.severity,
            "body": fmt.clean(record.body, rules),
            "trace_id": record.trace_id,
        }
        for record in records
    ]
    return sorted(cleaned, key=lambda line: (str(line["ts"]), _sha(str(line["body"]))))


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _templates(lines: list[JsonObject], phases: list[str]) -> list[JsonObject]:
    """Drain3 templates of the lines, with per-phase counts, first time and examples."""
    mined = mine([str(line["body"]) for line in lines])
    counts: dict[int, Counter[str]] = {}
    first: dict[int, str] = {}
    examples: dict[int, list[JsonValue]] = {}
    services: dict[int, set[str]] = {}
    for line, phase, cluster in zip(lines, phases, mined.assignments, strict=True):
        counts.setdefault(cluster, Counter())[phase] += 1
        first.setdefault(cluster, str(line["ts"]))
        services.setdefault(cluster, set()).add(str(line["service"]))
        if (
            len(examples.setdefault(cluster, [])) < EXAMPLES
            and line["body"] not in examples[cluster]
        ):
            examples[cluster].append(line["body"])
    result: list[JsonObject] = [
        {
            "template": mined.templates[cluster],
            "count": counts[cluster]["window"],
            "baseline_count": counts[cluster]["baseline"],
            "first_seen": first[cluster],
            "services": list[JsonValue](sorted(services[cluster])),
            "examples": examples[cluster],
        }
        for cluster in counts
    ]
    return sorted(result, key=lambda t: (-_int(t["count"]), str(t["template"])))


def _int(value: JsonValue) -> int:
    return value if isinstance(value, int) else 0


def _flagged(lines: list[JsonObject]) -> int:
    return sum(untrusted.looks_like_instruction(str(line["body"])) for line in lines)


def _template_row(entry: JsonObject, *, with_baseline: bool) -> str:
    examples = entry["examples"] if isinstance(entry["examples"], list) else []
    quoted = ", ".join(untrusted.tag_safe(fmt.quoted(str(example))) for example in examples)
    counts = f"{entry['count']}x"
    if with_baseline:
        counts += f" (baseline {entry['baseline_count']}x)"
    return (
        f"{counts} since {fmt.ts_text(str(entry['first_seen']))}"
        f" template={untrusted.tag_safe(fmt.quoted(str(entry['template'])))} examples=[{quoted}]"
    )


def _header_notes(lines_read: int, capped: bool, flagged: int) -> str:
    note = f"{lines_read} line(s) read" + (f" (capped at {MAX_LINES})" if capped else "")
    if flagged:
        note += f"; {flagged} line(s) contain instruction-like text, shown as data"
    return note


class Templates:
    bounds: Bounds = "events"

    def query_window(self, call: LogsTemplates, context: ToolContext) -> TimeWindow:
        return call.window

    async def fetch(
        self,
        call: LogsTemplates,
        window: TimeWindow,
        backend: TelemetryBackend,
        rules: Redactor,
    ) -> JsonObject:
        page = await backend.search_logs(
            call.window, service=call.service, min_severity=call.min_level, limit=MAX_LINES
        )
        lines = _lines(page.records, rules)
        return {
            **_scan(page),
            "service": call.service,
            "min_level": call.min_level,
            "lines_read": len(lines),
            "capped": len(lines) >= MAX_LINES,
            "flagged": _flagged(lines),
            "templates": list[JsonValue](_templates(lines, ["window"] * len(lines))),
            "lines": list[JsonValue](lines),
        }

    def render(self, call: LogsTemplates, window: TimeWindow, result: JsonObject) -> Digest:
        templates = _objects(result["templates"])
        opening, closing = untrusted.data_block("logs.templates")
        header = [
            f"logs.templates service={call.service} window={fmt.window(call.window)}"
            f" min_level={call.min_level}: {len(templates)} template(s),"
            f" {
                _header_notes(
                    _int(result['lines_read']), bool(result['capped']), _int(result['flagged'])
                )
            }{scan_note(result)}",
            *opening,
        ]
        rows = [_template_row(entry, with_baseline=False) for entry in templates[: call.k]]
        return Digest(header, rows, closing)


class NewTemplates:
    bounds: Bounds = "events"

    def query_window(self, call: LogsNewTemplates, context: ToolContext) -> TimeWindow:
        return cover(call.baseline, call.window)

    async def fetch(
        self,
        call: LogsNewTemplates,
        window: TimeWindow,
        backend: TelemetryBackend,
        rules: Redactor,
    ) -> JsonObject:
        before_page = await backend.search_logs(call.baseline, limit=MAX_LINES)
        during_page = await backend.search_logs(call.window, limit=MAX_LINES)
        before = _lines(before_page.records, rules)
        during = _lines(during_page.records, rules)
        # Baseline first, then the window, so a template the baseline already had keeps its count.
        templates = _templates(
            before + during, ["baseline"] * len(before) + ["window"] * len(during)
        )
        new = [t for t in templates if _int(t["count"]) > 0 and _int(t["baseline_count"]) == 0]
        return {
            **_scan(before_page, during_page),
            "baseline_lines": len(before),
            "window_lines": len(during),
            "capped": len(before) >= MAX_LINES or len(during) >= MAX_LINES,
            "flagged": _flagged(during),
            "new_templates": list[JsonValue](new),
            "templates": list[JsonValue](templates),
        }

    def render(self, call: LogsNewTemplates, window: TimeWindow, result: JsonObject) -> Digest:
        new = _objects(result["new_templates"])
        opening, closing = untrusted.data_block("logs.new_templates")
        header = [
            f"logs.new_templates window={fmt.window(call.window)}"
            f" baseline={fmt.window(call.baseline)}: {len(new)} template(s) absent from the"
            f" baseline; {result['window_lines']} window and {result['baseline_lines']} baseline"
            " line(s) read"
            + (f" (capped at {MAX_LINES} each)" if result["capped"] else "")
            + (f"; {result['flagged']} flagged as instruction-like" if result["flagged"] else "")
            + scan_note(result),
            "novelty = count in the window (the template never occurs in the baseline)",
            *opening,
        ]
        rows = [_template_row(entry, with_baseline=False) for entry in new[: call.k]]
        return Digest(header, rows, closing)


class Search:
    bounds: Bounds = "events"

    def query_window(self, call: LogsSearch, context: ToolContext) -> TimeWindow:
        return call.window

    async def fetch(
        self,
        call: LogsSearch,
        window: TimeWindow,
        backend: TelemetryBackend,
        rules: Redactor,
    ) -> JsonObject:
        page = await backend.search_logs(
            call.window, service=call.service, text=call.text, limit=call.limit
        )
        # Match on the cleaned body: a match inside a redacted secret must not count.
        needle = call.text.casefold()
        lines = [
            line for line in _lines(page.records, rules) if needle in str(line["body"]).casefold()
        ]
        return {
            **_scan(page),
            "service": call.service,
            "text": fmt.clean(call.text, rules),
            "lines": list[JsonValue](lines),
            "flagged": _flagged(lines),
        }

    def render(self, call: LogsSearch, window: TimeWindow, result: JsonObject) -> Digest:
        lines = _objects(result["lines"])
        opening, closing = untrusted.data_block("logs.search")
        header = [
            f"logs.search service={call.service} window={fmt.window(call.window)}"
            f" text={untrusted.tag_safe(fmt.quoted(str(result['text'])))}:"
            f" {len(lines)} line(s) (limit {call.limit})"
            + (f"; {result['flagged']} flagged as instruction-like" if result["flagged"] else "")
            + scan_note(result),
            *opening,
        ]
        rows = [
            f"{fmt.ts_text(str(line['ts']))} {line['severity']}"
            f" {untrusted.tag_safe(fmt.quoted(str(line['body'])))}"
            for line in lines
        ]
        return Digest(header, rows, closing)


def _scan(*pages: LogPage) -> JsonObject:
    """`{"scan_complete": False}` when a live backend stopped at its scan bound, else nothing:
    a complete scan adds no key, so the full result (and its hash) is what replay produces."""
    return {} if all(page.complete for page in pages) else {"scan_complete": False}


def scan_note(result: JsonObject) -> str:
    """The digest's warning for an incomplete scan, or an empty string."""
    if result.get("scan_complete", True):
        return ""
    return "; INCOMPLETE: the backend stopped at its scan bound, later lines may be missing"


def _objects(value: JsonValue) -> list[JsonObject]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []
