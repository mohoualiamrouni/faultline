import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from faultline.domain.contracts import Budget
from faultline.domain.errors import BudgetExceeded
from faultline.llm.budgets import BudgetTracker
from faultline.llm.types import TokenUsage

T0 = datetime(2026, 9, 25, 12, 0, tzinfo=UTC)


class Clock:
    def __init__(self, now: datetime = T0) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


def budget(**overrides: float) -> Budget:
    limits: dict[str, float] = {
        "max_llm_calls": 5,
        "max_tool_calls": 5,
        "max_tokens": 1000,
        "max_usd": 0.10,
        "max_wall_seconds": 60,
    }
    return Budget.model_validate(limits | overrides)


async def test_reserve_counts_calls_until_the_limit() -> None:
    tracker = BudgetTracker(budget(max_llm_calls=2), T0, clock=Clock())
    await tracker.reserve_llm_call()
    await tracker.reserve_llm_call()
    with pytest.raises(BudgetExceeded) as caught:
        await tracker.reserve_llm_call()
    assert caught.value.dimension == "llm_calls"
    assert tracker.usage().llm_calls == 2


async def test_tool_calls_have_their_own_limit() -> None:
    tracker = BudgetTracker(budget(max_tool_calls=1), T0, clock=Clock())
    await tracker.reserve_tool_call()
    with pytest.raises(BudgetExceeded, match="tool_calls"):
        await tracker.reserve_tool_call()
    await tracker.reserve_llm_call()


async def test_deadline_is_absolute_and_shared() -> None:
    clock = Clock()
    tracker = BudgetTracker(budget(max_wall_seconds=60), T0, clock=clock)
    clock.now = T0 + timedelta(seconds=59)
    assert tracker.seconds_left() == 1
    await tracker.reserve_llm_call()
    clock.now = T0 + timedelta(seconds=60)
    with pytest.raises(BudgetExceeded) as caught:
        await tracker.reserve_llm_call()
    assert caught.value.dimension == "deadline"
    assert tracker.remaining().seconds == 0


async def test_usage_crossing_a_limit_is_recorded_and_blocks_the_next_call() -> None:
    tracker = BudgetTracker(budget(max_usd=0.01), T0, clock=Clock())
    await tracker.reserve_llm_call()
    await tracker.record_llm_usage(TokenUsage(input_tokens=10), Decimal("0.02"))
    assert tracker.usage().usd == 0.02
    assert tracker.remaining().usd == 0
    with pytest.raises(BudgetExceeded, match="usd"):
        await tracker.reserve_llm_call()


async def test_parallel_reservations_never_exceed_the_limit() -> None:
    tracker = BudgetTracker(budget(max_llm_calls=3), T0, clock=Clock())
    results = await asyncio.gather(
        *(tracker.reserve_llm_call() for _ in range(10)), return_exceptions=True
    )
    assert sum(result is None for result in results) == 3
    assert all(isinstance(r, BudgetExceeded) for r in results if r is not None)


steps = st.lists(
    st.tuples(st.integers(0, 400), st.decimals(min_value=0, max_value=Decimal("0.05"), places=4)),
    max_size=12,
)


@given(steps=steps)
async def test_raises_exactly_when_a_limit_is_reached(steps: list[tuple[int, Decimal]]) -> None:
    limits = budget()
    tracker = BudgetTracker(limits, T0, clock=Clock())
    calls, tokens, usd = 0, 0, Decimal(0)
    for step_tokens, step_usd in steps:
        exhausted = (
            calls >= limits.max_llm_calls
            or tokens >= limits.max_tokens
            or usd >= Decimal(str(limits.max_usd))
        )
        if exhausted:
            with pytest.raises(BudgetExceeded):
                await tracker.reserve_llm_call()
            break
        await tracker.reserve_llm_call()
        await tracker.record_llm_usage(TokenUsage(output_tokens=step_tokens), step_usd)
        calls, tokens, usd = calls + 1, tokens + step_tokens, usd + step_usd
        remaining = tracker.remaining()
        assert remaining.llm_calls >= 0
        assert remaining.tokens >= 0
        assert remaining.usd >= 0
        assert remaining.tokens == max(0, limits.max_tokens - tokens)
