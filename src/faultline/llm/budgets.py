"""Budget tracking for one investigation (SPEC 6.2).

One `BudgetTracker` per investigation, shared by every node and parallel specialist, so they draw
from one pool and one clock. A model call is reserved before it is made and settled after:

- `reserve_llm_call(worst_tokens, worst_usd)` checks the deadline, the call count, and the tokens
  and USD already spent plus the worst case of every call still in flight, then holds this call's
  worst case. Parallel specialists therefore cannot overshoot a cap by N calls at once: the
  overshoot is bounded by the worst case of one call.
- `settle(reservation, usage, usd)` releases the hold and charges the actual usage. The usage of a
  call that crosses a cap is still charged, since the money is spent; the next reservation is
  refused.
"""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import NoReturn

from faultline.domain.contracts import Budget, BudgetUsage
from faultline.domain.errors import BudgetExceeded
from faultline.llm.types import TokenUsage
from faultline.observability.logging import get_logger

log = get_logger(__name__)


def utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class Reservation:
    """The worst case held for one call in flight, released by `BudgetTracker.settle`."""

    tokens: int
    usd: Decimal


@dataclass(frozen=True)
class BudgetRemaining:
    """What is left of each limit, never below zero."""

    llm_calls: int
    tool_calls: int
    tokens: int
    usd: Decimal
    seconds: float


class BudgetTracker:
    def __init__(
        self,
        budget: Budget,
        started_at: datetime,
        *,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self.budget = budget
        self.started_at = started_at
        self.deadline = budget.deadline(started_at)
        self._clock = clock
        self._lock = asyncio.Lock()
        self._llm_calls = 0
        self._tool_calls = 0
        self._usage = TokenUsage()
        self._usd = Decimal(0)
        self._held_tokens = 0
        self._held_usd = Decimal(0)
        self._max_usd = Decimal(str(budget.max_usd))

    def seconds_left(self) -> float:
        return max(0.0, (self.deadline - self._clock()).total_seconds())

    async def reserve_llm_call(
        self, worst_tokens: int = 0, worst_usd: Decimal = Decimal(0)
    ) -> Reservation:
        """Count one model call and hold its worst case, or raise `BudgetExceeded` naming the
        limit that is exhausted."""
        async with self._lock:
            self._check_shared(held=True)
            if self._llm_calls >= self.budget.max_llm_calls:
                self._exceeded("llm_calls", f"{self._llm_calls} of {self.budget.max_llm_calls}")
            self._llm_calls += 1
            self._held_tokens += worst_tokens
            self._held_usd += worst_usd
            return Reservation(tokens=worst_tokens, usd=worst_usd)

    def settle(self, reservation: Reservation, usage: TokenUsage, usd: Decimal) -> None:
        """Release a reservation and charge the call's actual usage. Never raises, never awaits
        (safe in a `finally` during cancellation): the call already happened."""
        self._held_tokens -= reservation.tokens
        self._held_usd -= reservation.usd
        self._usage = self._usage + usage
        self._usd += usd

    async def reserve_tool_call(self) -> None:
        """Count one tool call, or raise `BudgetExceeded`."""
        async with self._lock:
            self._check_shared(held=False)
            if self._tool_calls >= self.budget.max_tool_calls:
                self._exceeded("tool_calls", f"{self._tool_calls} of {self.budget.max_tool_calls}")
            self._tool_calls += 1

    def remaining(self) -> BudgetRemaining:
        return BudgetRemaining(
            llm_calls=max(0, self.budget.max_llm_calls - self._llm_calls),
            tool_calls=max(0, self.budget.max_tool_calls - self._tool_calls),
            tokens=max(0, self.budget.max_tokens - self._usage.total_tokens),
            usd=max(Decimal(0), self._max_usd - self._usd),
            seconds=self.seconds_left(),
        )

    def usage(self) -> BudgetUsage:
        return BudgetUsage(
            llm_calls=self._llm_calls,
            tool_calls=self._tool_calls,
            input_tokens=self._usage.total_input_tokens,
            output_tokens=self._usage.output_tokens,
            cached_tokens=self._usage.cache_read_input_tokens,
            usd=float(self._usd),
            wall_seconds=max(0.0, (self._clock() - self.started_at).total_seconds()),
        )

    def _check_shared(self, *, held: bool) -> None:
        if self._clock() >= self.deadline:
            self._exceeded("deadline", f"deadline {self.deadline.isoformat()} passed")
        tokens = self._usage.total_tokens + (self._held_tokens if held else 0)
        if tokens >= self.budget.max_tokens:
            self._exceeded("tokens", f"{tokens} of {self.budget.max_tokens}, in-flight included")
        usd = self._usd + (self._held_usd if held else Decimal(0))
        if usd >= self._max_usd:
            self._exceeded("usd", f"{usd} of {self._max_usd}, in-flight included")

    def _exceeded(self, dimension: str, detail: str) -> NoReturn:
        log.warning("budget.exceeded", dimension=dimension, detail=detail)
        raise BudgetExceeded(dimension, f"budget exhausted: {dimension} ({detail})")
