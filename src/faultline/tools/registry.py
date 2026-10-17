"""The tool registry: one entry point for every tool call (SPEC 6.4).

`ToolRegistry.call` runs the same steps for every tool, in this order:
1. the agent's allowlist (`ToolPermissionDenied` otherwise: a policy violation, never evidence);
2. windows clamped to the range the handler declares: the events' range for traces and logs,
   the investigation's range otherwise (`windows.clamp_call`);
3. one tool call charged to the investigation budget, repeated calls included;
4. a repeated identical query in the same investigation returns the latest earlier evidence id with
   a note and writes nothing (SPEC 6.4 rule 5), unless that row was `unavailable`: a transient
   failure is retried;
5. the handler fetches the full result under a timeout, through a cache;
6. the full result is stored as canonical JSON and hashed, the digest is built from the full result
   only and fitted to the token budget, and one `Evidence` row is written with its outcome.

Failures that the investigation should see become evidence, never exceptions (SPEC 11): an
unreachable backend or a timeout is an `unavailable` row, a refused window or another `ToolError`
an `error` row, and any unexpected exception from a handler an `error` row with a fixed message and
a log line naming only the exception class. Messages that reach a digest are Faultline's own and
are quoted there. Only `ok` rows replay (`recompute`); failure rows record what happened.

The cache is keyed by the backend's `cache_identity` and the query, so two backends over different
data never share an entry. It holds canonical bytes (a hit is a fresh copy), at most
`CACHE_MAX_ENTRIES` entries and `CACHE_MAX_BYTES` bytes, least recently used first out; live entries
expire after `LIVE_CACHE_TTL`. Failures are never cached (security review of slice 3).
"""

import asyncio
import json
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Final, Literal, Protocol

from pydantic import JsonValue

from faultline.domain.base import Contract, TimeWindow
from faultline.domain.calls import AnyToolCall, call_windows
from faultline.domain.contracts import Evidence, QuerySpec
from faultline.domain.errors import BackendUnavailable, ToolError, ToolPermissionDenied
from faultline.llm.budgets import BudgetTracker, utc_now
from faultline.observability.logging import get_logger
from faultline.security.redaction import Redactor, redactor
from faultline.telemetry.backend import TelemetryBackend
from faultline.tools import budget as token_budget
from faultline.tools import digests as fmt
from faultline.tools import untrusted
from faultline.tools.digests import Digest
from faultline.tools.evidence import (
    EvidenceSink,
    call_key,
    canonical_bytes,
    new_evidence_id,
    sha256_hex,
)
from faultline.tools.windows import clamp_call

log = get_logger(__name__)

JsonObject = dict[str, JsonValue]
Outcome = Literal["ok", "unavailable", "error"]
DEFAULT_TIMEOUT_SECONDS: Final = 10.0
LIVE_CACHE_TTL: Final = timedelta(seconds=30)
CACHE_MAX_ENTRIES: Final = 256
CACHE_MAX_BYTES: Final = 64 * 1024 * 1024
INTERNAL_ERROR: Final = "the tool failed with an internal error"
Bounds = Literal["events", "investigation"]
REFUSED_TEXT: Final = (
    "the call's text contains something redaction masks (a secret, an address, a card number);"
    " search without it"
)


@dataclass(frozen=True)
class ToolContext:
    investigation_id: str
    agent: str
    backend: TelemetryBackend
    sink: EvidenceSink
    bounds: TimeWindow  # the investigation's range; every call window is cut to it
    topology_window: TimeWindow  # the window the service graph comes from (the reference window)
    budget: BudgetTracker | None = None
    clock: Callable[[], datetime] = utc_now
    token_budget: int = token_budget.DEFAULT_BUDGET
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
    # The range trace and log windows are cut to, when narrower than `bounds` (ADR 0010: the
    # alert's events, the same live and on replay, so replay never has to refuse a window).
    event_bounds: TimeWindow | None = None

    @property
    def event_window(self) -> TimeWindow:
        """The range traces and logs may be read in."""
        return self.event_bounds if self.event_bounds is not None else self.bounds


class ToolStats(Contract):
    outcome: Outcome
    rows_total: int
    rows_shown: int
    estimated_tokens: int
    elapsed_ms: float
    repeated: bool = False
    cached: bool = False


class ToolResult(Contract):
    """SPEC 6.4 rule 2: what a tool call returns to its caller."""

    digest: str
    evidence_id: str
    truncated: bool
    stats: ToolStats


class ToolHandler(Protocol):
    # The range the handler's windows are cut to: "events" for a handler that reads traces or
    # logs, "investigation" otherwise. Declared by each handler, never inferred from the tool's
    # name (security review, 2026-10-17).
    @property
    def bounds(self) -> Bounds: ...

    def query_window(self, call: Any, context: ToolContext) -> TimeWindow:
        """The range the query reads (it must cover the call's own windows)."""
        ...

    async def fetch(
        self, call: Any, window: TimeWindow, backend: TelemetryBackend, rules: Redactor
    ) -> JsonObject:
        """The full result, from the call, the query window and the redaction rules only (so an
        evidence row replays)."""
        ...

    def render(self, call: Any, window: TimeWindow, result: JsonObject) -> Digest:
        """The digest, from the full result only. Pure."""
        ...


@dataclass
class _CacheEntry:
    data: bytes
    stored_at: datetime


@dataclass
class ToolRegistry:
    handlers: Mapping[str, ToolHandler]
    allowlists: Mapping[str, frozenset[str]]
    _cache: OrderedDict[str, _CacheEntry] = field(default_factory=OrderedDict, init=False)
    _cache_bytes: int = field(default=0, init=False)

    def tools_for(self, agent: str) -> frozenset[str]:
        return self.allowlists.get(agent, frozenset()) & self.handlers.keys()

    async def call(self, context: ToolContext, call: AnyToolCall) -> ToolResult:
        started = time.perf_counter()
        if call.tool not in self.allowlists.get(context.agent, frozenset()):
            raise ToolPermissionDenied(f"agent {context.agent} may not call {call.tool}")
        handler = self.handlers.get(call.tool)
        if handler is None:
            raise ToolError(f"{call.tool} is not available in this build")
        if context.budget is not None:
            await context.budget.reserve_tool_call()
        rules = redactor()  # one redactor per call: it cleans, and the evidence records it
        call, redacted = untrusted.cleaned_call(call, rules)
        if redacted:
            spec = self._spec(call, _call_cover(call, context), context)
            refusal: JsonObject = {"outcome": "error", "reason": REFUSED_TEXT}
            return await self._record(context, spec, handler, refusal, started, rules)
        try:
            bounds, named = _bounds_for(handler, context)
            clamped = clamp_call(call, bounds, context.clock(), named)
            spec = self._spec(clamped, handler.query_window(clamped, context), context)
        except ToolError as error:
            spec = self._spec(call, _call_cover(call, context), context)
            return await self._record(context, spec, handler, _failure(error), started, rules)
        key = call_key(spec)
        earlier = await context.sink.find(context.investigation_id, key)
        if earlier is not None and earlier.outcome != "unavailable":
            return _repeated(earlier, started)
        result, cached = await self._fetch(context, spec, handler, rules)
        return await self._record(context, spec, handler, result, started, rules, cached, key)

    async def recompute(self, evidence: Evidence, backend: TelemetryBackend) -> bytes:
        """The canonical full result of an `ok` row's query, run again (evidence replay).

        A failure row is a record, not a query: replaying it is refused, so a window a model wrote
        and the registry refused never reaches a backend through replay.
        """
        if evidence.outcome != "ok":
            raise ToolError(
                f"{evidence.id} records a failure ({evidence.outcome}); it does not replay"
            )
        handler = self.handlers[evidence.query.tool]
        rules = redactor(evidence.redaction_version)
        result = await _run(handler, evidence.query, backend, DEFAULT_TIMEOUT_SECONDS, rules)
        return canonical_bytes(result)

    def _spec(self, call: AnyToolCall, window: TimeWindow, context: ToolContext) -> QuerySpec:
        backend = context.backend
        return QuerySpec(
            call=call, window=window, backend=backend.mode, snapshot_id=backend.snapshot_id
        )

    async def _fetch(
        self, context: ToolContext, spec: QuerySpec, handler: ToolHandler, rules: Redactor
    ) -> tuple[JsonObject, bool]:
        now = context.clock()
        key = f"{context.backend.cache_identity}|{rules.version}|{call_key(spec)}"
        self._evict_expired(now)
        entry = self._cache.get(key)
        if entry is not None:
            self._cache.move_to_end(key)
            return json.loads(entry.data), True
        result = await _run(handler, spec, context.backend, context.timeout_seconds, rules)
        if result.get("outcome", "ok") == "ok":
            self._store(key, spec.backend, result, now)
        return result, False

    def _store(self, key: str, mode: str, result: JsonObject, now: datetime) -> None:
        try:
            data = canonical_bytes(result)
        except ValueError:
            return  # `_record` turns it into an error row
        if len(data) > CACHE_MAX_BYTES:
            return
        stored_at = now if mode == "live" else datetime.max.replace(tzinfo=now.tzinfo)
        self._cache[key] = _CacheEntry(data, stored_at)
        self._cache_bytes += len(data)
        while len(self._cache) > CACHE_MAX_ENTRIES or self._cache_bytes > CACHE_MAX_BYTES:
            _, evicted = self._cache.popitem(last=False)
            self._cache_bytes -= len(evicted.data)

    def _evict_expired(self, now: datetime) -> None:
        for key in [
            k for k, entry in self._cache.items() if now - entry.stored_at > LIVE_CACHE_TTL
        ]:
            self._cache_bytes -= len(self._cache.pop(key).data)

    async def _record(
        self,
        context: ToolContext,
        spec: QuerySpec,
        handler: ToolHandler,
        result: JsonObject,
        started: float,
        rules: Redactor,
        cached: bool = False,
        key: str | None = None,
    ) -> ToolResult:
        outcome = _outcome(result)
        try:
            data = canonical_bytes(result)
            digest = (
                handler.render(spec.call, spec.window, result)
                if outcome == "ok"
                else Digest([f"{spec.tool}: {outcome}: {fmt.quoted(str(result['reason']))}"])
            )
        except Exception as error:  # noqa: BLE001  any rendering failure becomes an error row
            log.error(
                "tool.render_failed",
                investigation_id=context.investigation_id,
                tool=spec.tool,
                error=type(error).__name__,
            )
            result, outcome = {"outcome": "error", "reason": INTERNAL_ERROR}, "error"
            data = canonical_bytes(result)
            digest = Digest([f"{spec.tool}: error: {fmt.quoted(INTERNAL_ERROR)}"])
        fitted = token_budget.fit_to_budget(
            digest.header, digest.rows, context.token_budget, digest.footer
        )
        evidence = Evidence(
            id=new_evidence_id(),
            investigation_id=context.investigation_id,
            agent=context.agent,
            query=spec,
            digest=fitted.text,
            full_result_ref=await context.sink.store_full_result(data),
            full_result_sha256=sha256_hex(data),
            redaction_version=rules.version,
            outcome=outcome,
            created_at=context.clock(),
        )
        await context.sink.append(evidence, key or call_key(spec))
        return ToolResult(
            digest=fitted.text,
            evidence_id=evidence.id,
            # A live log scan that stopped at its bound is truncated data, not only a fitted digest.
            truncated=fitted.truncated or result.get("scan_complete") is False,
            stats=ToolStats(
                outcome=outcome,
                rows_total=fitted.rows_total,
                rows_shown=fitted.rows_shown,
                estimated_tokens=token_budget.estimate_tokens(fitted.text),
                elapsed_ms=_elapsed_ms(started),
                cached=cached,
            ),
        )


async def _run(
    handler: ToolHandler,
    spec: QuerySpec,
    backend: TelemetryBackend,
    timeout_seconds: float,
    rules: Redactor,
) -> JsonObject:
    """The handler's full result, or a failure result with a fixed message."""
    try:
        async with asyncio.timeout(timeout_seconds):
            return await handler.fetch(spec.call, spec.window, backend, rules)
    except TimeoutError:
        return {"outcome": "unavailable", "reason": f"timed out after {timeout_seconds:g} s"}
    except BackendUnavailable:
        return {"outcome": "unavailable", "reason": "the backend is unavailable"}
    except ToolError as error:
        return _failure(error)
    except Exception as error:  # noqa: BLE001  SPEC 11: a tool failure is evidence, not a crash
        log.error("tool.failed", tool=spec.tool, error=type(error).__name__)
        return {"outcome": "error", "reason": INTERNAL_ERROR}


def _outcome(result: JsonObject) -> Outcome:
    value = result.get("outcome", "ok")
    return value if value in ("unavailable", "error") else "ok"  # type: ignore[return-value]


def _failure(error: ToolError) -> JsonObject:
    return {"outcome": "error", "reason": fmt.clean(str(error))}


def _bounds_for(handler: ToolHandler, context: ToolContext) -> tuple[TimeWindow, str]:
    """The range the handler's windows are cut to, and its name for a refusal."""
    if handler.bounds == "events":
        return context.event_window, "the events' range"
    return context.bounds, "the investigation range"


def _call_cover(call: AnyToolCall, context: ToolContext) -> TimeWindow:
    windows = call_windows(call)
    if not windows:
        return context.bounds
    return TimeWindow(start=min(w.start for w in windows), end=max(w.end for w in windows))


def _repeated(earlier: Evidence, started: float) -> ToolResult:
    note = (
        f"repeated call: identical to {earlier.id}, whose result is unchanged; "
        "use that evidence instead of calling again"
    )
    return ToolResult(
        digest=note,
        evidence_id=earlier.id,
        truncated=False,
        stats=ToolStats(
            outcome=earlier.outcome,
            rows_total=0,
            rows_shown=0,
            estimated_tokens=token_budget.estimate_tokens(note),
            elapsed_ms=_elapsed_ms(started),
            repeated=True,
        ),
    )


def _elapsed_ms(started: float) -> float:
    return round((time.perf_counter() - started) * 1000, 3)
