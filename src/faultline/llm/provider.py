"""The provider protocol. Only modules under `faultline.llm` implement or call it (rule 1)."""

from typing import Protocol

from faultline.llm.types import LLMRequest, LLMResponse


class LLMProvider(Protocol):
    @property
    def name(self) -> str:
        """The `gen_ai.provider.name` value, for example "anthropic"."""
        ...

    @property
    def attempts_per_call(self) -> int:
        """HTTP attempts one `complete` may make, retries included. Each may be billed, so the
        budget holds the worst case of every attempt."""
        ...

    async def complete(self, request: LLMRequest) -> LLMResponse:
        """Run one request. Raise `ProviderRejected` when the request was refused unprocessed,
        `ProviderTimeout` or `ProviderUnavailable` when retrying later may help, and
        `ProviderError` otherwise. Raise outside the SDK's exception handler, so the SDK error
        (whose request holds the prompt and the key) is not kept as `__context__`."""
        ...
