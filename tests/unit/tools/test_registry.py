"""The registry's contract (SPEC 6.4 rules 2, 3, 5, 6; SPEC 11)."""

import asyncio
import dataclasses
from datetime import timedelta
from typing import Any

import pytest

from faultline.domain.base import TimeWindow
from faultline.domain.calls import MetricsServiceKpis
from faultline.domain.contracts import Budget
from faultline.domain.errors import (
    BackendUnavailable,
    BudgetExceeded,
    ToolError,
    ToolPermissionDenied,
)
from faultline.llm.budgets import BudgetTracker
from faultline.security.redaction import REDACTION_VERSION
from faultline.telemetry.replay.backend import ReplayBackend
from faultline.tools.catalog import HANDLERS, default_registry
from faultline.tools.evidence import InMemoryEvidenceSink, canonical_bytes, sha256_hex
from faultline.tools.registry import ToolContext, ToolRegistry
from faultline.tools.windows import FUTURE_SKEW
from tests.fixtures import synthetic_snapshot as fixture
from tests.unit.tools.conftest import MIN, T0, TOOL_CALLS, call, make_context, window

KPIS = call(TOOL_CALLS["metrics_service_kpis"])


class CountingBackend:
    """Wraps a backend and counts series queries; can fail or hang on demand."""

    def __init__(self, inner: ReplayBackend, *, fail: bool = False, hang: bool = False) -> None:
        self.inner, self.fail, self.hang, self.series_queries = inner, fail, hang, 0

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)

    async def query_series(self, *args: Any, **kwargs: Any) -> Any:
        self.series_queries += 1
        if self.fail:
            raise BackendUnavailable("prometheus: connection refused to 10.0.0.1 (secret)")
        if self.hang:
            await asyncio.sleep(10)
        return await self.inner.query_series(*args, **kwargs)


async def test_every_call_writes_one_evidence_row(
    registry: ToolRegistry, context: ToolContext, sink: InMemoryEvidenceSink
) -> None:
    for payload in TOOL_CALLS.values():
        result = await registry.call(context, call(payload))
        assert result.stats.outcome == "ok"
        [row] = [row for row in sink.rows if row.id == result.evidence_id]
        assert row.digest == result.digest
        assert row.investigation_id == "inv-1"
        assert row.agent == "cli"
        assert row.redaction_version == REDACTION_VERSION
        assert row.query.backend == "replay"
        assert row.query.snapshot_id == fixture.SNAPSHOT_ID
        assert row.id.startswith("ev_")
    assert len(sink.rows) == len(TOOL_CALLS)


async def test_replaying_a_query_spec_reproduces_the_hash(
    registry: ToolRegistry, context: ToolContext, sink: InMemoryEvidenceSink
) -> None:
    for payload in TOOL_CALLS.values():
        await registry.call(context, call(payload))
    for row in sink.rows:
        data = await registry.recompute(row, context.backend)
        assert sha256_hex(data) == row.full_result_sha256
        assert await sink.full_result(row.full_result_ref) == data


async def test_a_repeated_call_returns_the_earlier_evidence(
    registry: ToolRegistry, context: ToolContext, sink: InMemoryEvidenceSink
) -> None:
    first = await registry.call(context, KPIS)
    again = await registry.call(context, KPIS)
    assert again.evidence_id == first.evidence_id
    assert again.stats.repeated
    assert f"identical to {first.evidence_id}" in again.digest
    assert len(sink.rows) == 1


async def test_another_investigation_gets_its_own_row_from_the_cache(
    registry: ToolRegistry, backend: ReplayBackend, sink: InMemoryEvidenceSink
) -> None:
    counting = CountingBackend(backend)
    first = await registry.call(make_context(counting, sink), KPIS)
    second = await registry.call(make_context(counting, sink, investigation_id="inv-2"), KPIS)
    assert second.evidence_id != first.evidence_id
    assert second.stats.cached
    assert second.digest == first.digest
    assert counting.series_queries == 7  # one per catalog metric, once


async def test_budget_is_charged_for_every_call_including_repeats(
    registry: ToolRegistry, backend: ReplayBackend, sink: InMemoryEvidenceSink
) -> None:
    limits = Budget(max_llm_calls=1, max_tool_calls=2, max_tokens=1, max_usd=1, max_wall_seconds=60)
    tracker = BudgetTracker(limits, fixture.RECORDED_AT, clock=lambda: fixture.RECORDED_AT)
    context = make_context(backend, sink, budget=tracker)
    await registry.call(context, KPIS)
    await registry.call(context, KPIS)
    with pytest.raises(BudgetExceeded):
        await registry.call(context, KPIS)


async def test_an_agent_outside_the_allowlist_is_refused(
    registry: ToolRegistry, context: ToolContext, sink: InMemoryEvidenceSink
) -> None:
    with pytest.raises(ToolPermissionDenied):
        await registry.call(dataclasses.replace(context, agent="remediator"), KPIS)
    assert sink.rows == []


async def test_a_tool_without_a_handler_is_refused(context: ToolContext) -> None:
    registry = ToolRegistry(handlers={}, allowlists={"cli": frozenset({"traces.get"})})
    with pytest.raises(ToolError, match="not available"):
        await registry.call(context, call({"tool": "traces.get", "trace_id": "a" * 32}))


async def test_an_unavailable_backend_becomes_evidence_without_its_message(
    registry: ToolRegistry, backend: ReplayBackend, sink: InMemoryEvidenceSink
) -> None:
    result = await registry.call(make_context(CountingBackend(backend, fail=True), sink), KPIS)
    assert result.stats.outcome == "unavailable"
    assert result.digest == 'metrics.service_kpis: unavailable: "the backend is unavailable"'
    assert "secret" not in result.digest
    assert [row.id for row in sink.rows] == [result.evidence_id]


async def test_a_timeout_becomes_evidence(
    registry: ToolRegistry, backend: ReplayBackend, sink: InMemoryEvidenceSink
) -> None:
    context = make_context(CountingBackend(backend, hang=True), sink, timeout_seconds=0.05)
    result = await registry.call(context, KPIS)
    assert result.stats.outcome == "unavailable"
    assert "timed out after 0.05 s" in result.digest


async def test_failures_are_not_cached(
    registry: ToolRegistry, backend: ReplayBackend, sink: InMemoryEvidenceSink
) -> None:
    failing = CountingBackend(backend, fail=True)
    await registry.call(make_context(failing, sink), KPIS)
    failing.fail = False
    later = await registry.call(make_context(failing, sink, investigation_id="inv-2"), KPIS)
    assert later.stats.outcome == "ok"
    assert not later.stats.cached


async def test_windows_are_clamped_to_the_investigation_and_recorded(
    registry: ToolRegistry, backend: ReplayBackend, sink: InMemoryEvidenceSink
) -> None:
    bounds = TimeWindow(start=T0 - 60 * MIN, end=T0 + 5 * MIN)
    await registry.call(make_context(backend, sink, bounds=bounds), KPIS)
    [row] = sink.rows
    assert isinstance(row.query.call, MetricsServiceKpis)
    assert row.query.call.window == TimeWindow(start=T0 - 2 * MIN, end=T0 + 5 * MIN)
    assert row.query.window.end == T0 + 5 * MIN


@pytest.mark.parametrize(
    ("payload", "reason"),
    [
        ({"tool": "metrics.service_kpis", "service": "checkout", "window": window(20, 30)},
         "ends in the future"),
        ({"tool": "changes.recent", "service": None,
          "window": {"start": "2026-01-01T00:00:00Z", "end": "2026-01-01T01:00:00Z"}},
         "outside the investigation range"),
        # Inside the investigation's range, before the events' range (ADR 0010).
        ({"tool": "logs.search", "service": "payment", "text": "error",
          "window": window(-90, -80), "limit": 5},
         "outside the events' range"),
    ],
)  # fmt: skip
async def test_bad_windows_become_error_evidence(
    registry: ToolRegistry,
    context: ToolContext,
    sink: InMemoryEvidenceSink,
    payload: dict[str, Any],
    reason: str,
) -> None:
    result = await registry.call(context, call(payload))
    assert result.stats.outcome == "error"
    assert reason in result.digest
    assert [row.id for row in sink.rows] == [result.evidence_id]


def test_every_handler_declares_its_range() -> None:
    """Trace and log handlers are cut to the events' range, the others to the investigation's,
    as each handler declares it (security review, 2026-10-17)."""
    declared = {name: handler.bounds for name, handler in HANDLERS.items()}
    reads_events = {name for name in HANDLERS if name.split(".")[0] in {"logs", "traces"}}
    assert {name for name, bounds in declared.items() if bounds == "events"} == reads_events
    assert set(declared.values()) == {"events", "investigation"}


def test_future_skew_is_small() -> None:
    assert timedelta(0) < FUTURE_SKEW <= timedelta(minutes=2)


async def test_live_cache_expires(registry: ToolRegistry, backend: ReplayBackend) -> None:
    clock = {"now": fixture.RECORDED_AT}

    class Live(CountingBackend):
        mode = "live"
        snapshot_id = None

    live = Live(backend)
    for index, seconds in enumerate([0, 10, 45]):
        clock["now"] = fixture.RECORDED_AT + timedelta(seconds=seconds)
        context = make_context(live, InMemoryEvidenceSink(), investigation_id=f"inv-{index}",
                               clock=lambda: clock["now"])  # fmt: skip
        await registry.call(context, KPIS)
    assert live.series_queries == 14  # fetched at 0 s, cached at 10 s, expired at 45 s


def test_canonical_bytes_refuse_nan() -> None:
    with pytest.raises(ValueError, match="Out of range"):
        canonical_bytes({"x": float("nan")})


async def test_replay_applies_the_recorded_redaction_version(
    registry: ToolRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    """M1 plan, condition 2: evidence written when "1" was current replays with "1", so moving
    to "2" (which masks card numbers) does not change its full_result_sha256."""
    from faultline.security.redaction import REDACTION_VERSIONS
    from faultline.telemetry.types import ChangeEvent
    from faultline.tools import registry as registry_module
    from tests.unit.tools.fakes import FakeBackend

    card = "4111111111111111"
    backend = FakeBackend(changes=[ChangeEvent(
        id="c1", kind="config", target="billing", service=None, description=f"test card {card}",
        author=None, ts_earliest=T0, ts_latest=T0, observed_at=T0)])  # fmt: skip
    sink = InMemoryEvidenceSink()
    changes = call(TOOL_CALLS["changes_recent"])
    with monkeypatch.context() as patch:  # the past: version "1" is current
        patch.setattr(registry_module, "redactor", lambda version="1": REDACTION_VERSIONS[version])
        await registry.call(make_context(backend, sink), changes)
    [row] = sink.rows
    assert row.redaction_version == "1"
    assert card in (await sink.full_result(row.full_result_ref)).decode()
    replayed = await registry.recompute(row, backend)  # today: "2" is current
    assert sha256_hex(replayed) == row.full_result_sha256
    fresh = await default_registry().call(make_context(backend, InMemoryEvidenceSink()), changes)
    assert "[CARD]" in fresh.digest
