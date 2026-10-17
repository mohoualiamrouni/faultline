"""`changes.recent` (SPEC 6.4.1): deploys, flag and configuration changes in a window.

Each change is shown with its time interval, never a single time when the interval is wider than
zero (M1 plan, condition 3): the Verifier compares when a cause happened with when symptoms began.
Descriptions and authors are text from the change feed (people, and flag definitions written by
the flag watcher): sanitized, capped, JSON-quoted with tags neutralized, inside a data block.
"""

from faultline.domain.base import TimeWindow
from faultline.domain.calls import ChangesRecent
from faultline.security.redaction import Redactor
from faultline.telemetry.backend import TelemetryBackend
from faultline.telemetry.types import ChangeEvent
from faultline.tools import digests as fmt
from faultline.tools import untrusted
from faultline.tools.digests import Digest
from faultline.tools.registry import Bounds, JsonObject, ToolContext


def _change_json(change: ChangeEvent, rules: Redactor) -> JsonObject:
    data = change.model_dump(mode="json")
    data["target"] = fmt.clean_name(change.target, rules)
    data["service"] = None if change.service is None else fmt.clean_name(change.service, rules)
    data["description"] = fmt.clean(change.description, rules)
    data["author"] = None if change.author is None else fmt.clean(change.author, rules)
    return data


def when(earliest: str, latest: str) -> str:
    """`at T` for an exact time, `between A and B (N s)` otherwise. Pure."""
    first, last = fmt.parse(earliest), fmt.parse(latest)
    if first == last:
        return f"at {fmt.ts(first)}"
    return f"between {fmt.ts(first)} and {fmt.ts(last)} ({(last - first).total_seconds():g} s)"


class Recent:
    bounds: Bounds = "investigation"

    def query_window(self, call: ChangesRecent, context: ToolContext) -> TimeWindow:
        return call.window

    async def fetch(
        self,
        call: ChangesRecent,
        window: TimeWindow,
        backend: TelemetryBackend,
        rules: Redactor,
    ) -> JsonObject:
        changes = await backend.list_changes(call.window, service=call.service)
        return {
            "window": {"start": window.start.isoformat(), "end": window.end.isoformat()},
            "service": call.service,
            "changes": [_change_json(change, rules) for change in changes],
        }

    def render(self, call: ChangesRecent, window: TimeWindow, result: JsonObject) -> Digest:
        changes = [item for item in _list(result["changes"]) if isinstance(item, dict)]
        scope = f" service={call.service}" if call.service else ""
        flagged = sum(
            untrusted.looks_like_instruction(str(change["description"]))
            or untrusted.looks_like_instruction(str(change["author"] or ""))
            for change in changes
        )
        opening, closing = untrusted.data_block("changes.recent")
        header = [
            f"changes.recent window={fmt.window(call.window)}{scope}: {len(changes)} change(s)"
            + (f"; {flagged} flagged as instruction-like" if flagged else ""),
            "times are intervals when the feed knows a change only within a range",
            *opening,
        ]
        # Descriptions come from flag definitions (targeting rules) and from people: data,
        # quoted with tags neutralized (security review of slice 6, finding 2).
        rows = [
            f"{change['id']} [{change['kind']}] {fmt.name(_text(change['target']))}"
            f"{_scope(change)}"
            f" {when(str(change['ts_earliest']), str(change['ts_latest']))}:"
            f" {untrusted.tag_safe(fmt.quoted(str(change['description'])))}"
            f" by {untrusted.tag_safe(fmt.quoted(_text(change['author'])))}"
            for change in changes
        ]
        return Digest(header, rows, closing)


def _scope(change: dict[str, object]) -> str:
    service = _text(change["service"])
    return f" (service {fmt.name(service)})" if service else ""


def _text(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _list(value: object) -> list[object]:
    return list(value) if isinstance(value, list) else []
