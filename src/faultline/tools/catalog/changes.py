"""`changes.recent` (SPEC 6.4.1): deploys, flag and configuration changes in a window.

Each change is shown with its time interval, never a single time when the interval is wider than
zero (M1 plan, condition 3): the Verifier compares when a cause happened with when symptoms began.
Descriptions and authors are text from the change feed: sanitized, capped and JSON-quoted.
"""

from faultline.domain.base import TimeWindow
from faultline.domain.calls import ChangesRecent
from faultline.security.sanitize import sanitize
from faultline.telemetry.backend import TelemetryBackend
from faultline.telemetry.types import ChangeEvent
from faultline.tools import digests as fmt
from faultline.tools.digests import Digest
from faultline.tools.registry import JsonObject, ToolContext


def _change_json(change: ChangeEvent) -> JsonObject:
    data = change.model_dump(mode="json")
    data["description"] = sanitize(change.description).text
    data["author"] = None if change.author is None else sanitize(change.author).text
    return data


def when(earliest: str, latest: str) -> str:
    """`at T` for an exact time, `between A and B (N s)` otherwise. Pure."""
    first, last = fmt.parse(earliest), fmt.parse(latest)
    if first == last:
        return f"at {fmt.ts(first)}"
    return f"between {fmt.ts(first)} and {fmt.ts(last)} ({(last - first).total_seconds():g} s)"


class Recent:
    def query_window(self, call: ChangesRecent, context: ToolContext) -> TimeWindow:
        return call.window

    async def fetch(
        self, call: ChangesRecent, window: TimeWindow, backend: TelemetryBackend
    ) -> JsonObject:
        changes = await backend.list_changes(call.window, service=call.service)
        return {
            "window": {"start": window.start.isoformat(), "end": window.end.isoformat()},
            "service": call.service,
            "changes": [_change_json(change) for change in changes],
        }

    def render(self, call: ChangesRecent, window: TimeWindow, result: JsonObject) -> Digest:
        changes = [item for item in _list(result["changes"]) if isinstance(item, dict)]
        scope = f" service={call.service}" if call.service else ""
        header = [
            f"changes.recent window={fmt.window(call.window)}{scope}: {len(changes)} change(s)",
            "times are intervals when the feed knows a change only within a range",
        ]
        rows = [
            f"{change['id']} [{change['kind']}] {change['target']}"
            f"{' (service ' + str(change['service']) + ')' if change['service'] else ''}"
            f" {when(str(change['ts_earliest']), str(change['ts_latest']))}:"
            f" {fmt.quoted(str(change['description']))}"
            f" by {fmt.quoted(change['author'] if isinstance(change['author'], str) else None)}"
            for change in changes
        ]
        return Digest(header, rows)


def _list(value: object) -> list[object]:
    return list(value) if isinstance(value, list) else []
