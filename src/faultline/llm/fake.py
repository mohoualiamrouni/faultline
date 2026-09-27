"""`FakeLLM`: a scripted provider for tests (CLAUDE.md rule 7). It never touches the network.

Each script step answers one request, in order. A step is response text, an `LLMResponse`, an
exception to raise, or a callable that receives the request and returns (or awaits) one of those.
"""

import inspect
from collections import deque
from collections.abc import Awaitable, Callable, Iterable

from faultline.domain.errors import ProviderError
from faultline.llm.types import LLMRequest, LLMResponse, TokenUsage

type Reply = str | LLMResponse
type Step = Reply | BaseException | Callable[[LLMRequest], Reply | Awaitable[Reply]]


class FakeLLM:
    def __init__(
        self,
        script: Iterable[Step],
        *,
        usage: TokenUsage | None = None,
        name: str = "fake",
    ) -> None:
        self._script: deque[Step] = deque(script)
        self._usage = usage or TokenUsage(input_tokens=100, output_tokens=50)
        self._name = name
        self.requests: list[LLMRequest] = []

    @property
    def name(self) -> str:
        return self._name

    @property
    def attempts_per_call(self) -> int:
        return 1

    @property
    def remaining_steps(self) -> int:
        return len(self._script)

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        if not self._script:
            raise ProviderError(f"FakeLLM script exhausted after {len(self.requests) - 1} calls")
        step = self._script.popleft()
        if isinstance(step, BaseException):
            raise step
        reply = step(request) if callable(step) else step
        if inspect.isawaitable(reply):
            reply = await reply
        if isinstance(reply, LLMResponse):
            return reply
        return LLMResponse(
            text=reply,
            usage=self._usage,
            model=request.model,
            finish_reason="end_turn",
            constrained=True,
        )
