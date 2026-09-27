"""The tool registry: one entry point for every tool call (SPEC 6.4).

`ToolRegistry.call` runs the same steps for every tool, in this order:
1. the agent's allowlist (`ToolPermissionDenied` otherwise: a policy violation, never evidence);
2. windows clamped to the investigation's range (`windows.clamp_call`);
3. one tool call charged to the investigation budget, repeated calls included;
4. a repeated identical query in the same investigation returns the earlier evidence id with a note
   and writes nothing (SPEC 6.4 rule 5);
5. the handler fetches the full result under a timeout, through a cache (permanent in replay mode,
   `LIVE_CACHE_TTL` in live mode);
6. the full result is stored as canonical JSON and hashed, the digest is built from the full result
   only and fitted to the token budget, and one `Evidence` row is written.

Failures that the investigation should see become evidence, never exceptions (SPEC 11): an
unreachable backend or a timeout is an `unavailable` result, a window the data does not cover or
another `ToolError` is an `error` result. Their messages are Faultline's own, never backend text.
"""

import asyncio
import time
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
from faultline.security.redaction import REDACTION_VERSION
from faultline.telemetry.backend import TelemetryBackend
from faultline.tools import budget as token_budget
from faultline.tools.digests import Digest
from faultline.tools.evidence import (
    EvidenceSink,
    call_key,
    canonical_bytes,
    new_evidence_id,
    sha256_hex,
)
from faultline.tools.windows import clamp_call

JsonObject = dict[str, JsonValue]
Outcome = Literal["ok", "unavailable", "error"]
DEFAULT_TIMEOUT_SECONDS: Final = 10.0
LIVE_CACHE_TTL: Final = timedelta(seconds=30)


@dataclass(frozen=True)
class ToolContext:
    investigation_id: str
    agent: str
    backend: TelemetryBackend
    sink: EvidenceSink
    bounds: TimeWindow  # the investigation's range; every call window is cut to it
    topology_window: TimeWindow  # the window the service graph comes from (the control window)
    budget: BudgetTracker | None = None
    clock: Callable[[], datetime] = utc_now
    token_budget: int = token_budget.DEFAULT_BUDGET
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS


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
    def query_window(self, call: Any, context: ToolContext) -> TimeWindow:
        """The range the query reads (it must cover the call's own windows)."""
        ...

    async def fetch(self, call: Any, window: TimeWindow, backend: TelemetryBackend) -> JsonObject:
        """The full result, from the call and the query window only (so a `QuerySpec` replays)."""
        ...

    def render(self, call: Any, window: TimeWindow, result: JsonObject) -> Digest:
        """The digest, from the full result only. Pure."""
        ...


@dataclass
class _CacheEntry:
    result: JsonObject
    outcome: Outcome
    stored_at: datetime


@dataclass
class ToolRegistry:
    handlers: Mapping[str, ToolHandler]
    allowlists: Mapping[str, frozenset[str]]
    _cache: dict[str, _CacheEntry] = field(default_factory=dict, init=False)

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
        try:
            clamped = clamp_call(call, context.bounds, context.clock())
            spec = self._spec(clamped, handler.query_window(clamped, context), context)
        except ToolError as error:
            spec = self._spec(call, _call_cover(call, context), context)
            return await self._record(context, spec, handler, "error", _failure(error), started)
        key = call_key(spec)
        if (earlier := await context.sink.find(context.investigation_id, key)) is not None:
            return _repeated(earlier, started)
        result, outcome, cached = await self._fetch(context, spec, handler, key)
        return await self._record(context, spec, handler, outcome, result, started, cached, key)

    async def recompute(self, spec: QuerySpec, backend: TelemetryBackend) -> bytes:
        """The canonical full result of a recorded query, run again (evidence replay)."""
        handler = self.handlers[spec.tool]
        result, _ = await _run(handler, spec, backend, DEFAULT_TIMEOUT_SECONDS)
        return canonical_bytes(result)

    def _spec(self, call: AnyToolCall, window: TimeWindow, context: ToolContext) -> QuerySpec:
        backend = context.backend
        return QuerySpec(
            call=call, window=window, backend=backend.mode, snapshot_id=backend.snapshot_id
        )

    async def _fetch(
        self, context: ToolContext, spec: QuerySpec, handler: ToolHandler, key: str
    ) -> tuple[JsonObject, Outcome, bool]:
        now = context.clock()
        entry = self._cache.get(key)
        if entry is not None and (
            spec.backend == "replay" or now - entry.stored_at <= LIVE_CACHE_TTL
        ):
            return entry.result, entry.outcome, True
        result, outcome = await _run(handler, spec, context.backend, context.timeout_seconds)
        if outcome == "ok":
            self._cache[key] = _CacheEntry(result, outcome, now)
        return result, outcome, False

    async def _record(
        self,
        context: ToolContext,
        spec: QuerySpec,
        handler: ToolHandler,
        outcome: Outcome,
        result: JsonObject,
        started: float,
        cached: bool = False,
        key: str | None = None,
    ) -> ToolResult:
        data = canonical_bytes(result)
        digest = (
            handler.render(spec.call, spec.window, result)
            if outcome == "ok"
            else Digest([f"{spec.tool}: {outcome}: {result['reason']}"])
        )
        fitted = token_budget.fit_to_budget(digest.header, digest.rows, context.token_budget)
        evidence = Evidence(
            id=new_evidence_id(),
            investigation_id=context.investigation_id,
            agent=context.agent,
            query=spec,
            digest=fitted.text,
            full_result_ref=await context.sink.store_full_result(data),
            full_result_sha256=sha256_hex(data),
            redaction_version=REDACTION_VERSION,
            created_at=context.clock(),
        )
        await context.sink.append(evidence, key or call_key(spec))
        return ToolResult(
            digest=fitted.text,
            evidence_id=evidence.id,
            truncated=fitted.truncated,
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
    handler: ToolHandler, spec: QuerySpec, backend: TelemetryBackend, timeout_seconds: float
) -> tuple[JsonObject, Outcome]:
    try:
        async with asyncio.timeout(timeout_seconds):
            return await handler.fetch(spec.call, spec.window, backend), "ok"
    except TimeoutError:
        reason = f"timed out after {timeout_seconds:g} s"
        return {"outcome": "unavailable", "reason": reason}, "unavailable"
    except BackendUnavailable:
        return {"outcome": "unavailable", "reason": "the backend is unavailable"}, "unavailable"
    except ToolError as error:
        return _failure(error), "error"


def _failure(error: ToolError) -> JsonObject:
    return {"outcome": "error", "reason": str(error)}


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
            outcome="ok",
            rows_total=0,
            rows_shown=0,
            estimated_tokens=token_budget.estimate_tokens(note),
            elapsed_ms=_elapsed_ms(started),
            repeated=True,
        ),
    )


def _elapsed_ms(started: float) -> float:
    return round((time.perf_counter() - started) * 1000, 3)
