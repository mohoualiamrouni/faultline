"""The provider protocol. Only modules under `faultline.llm` implement or call it (rule 1)."""

from typing import Protocol

from faultline.llm.types import LLMRequest, LLMResponse


class LLMProvider(Protocol):
    @property
    def name(self) -> str:
        """The `gen_ai.provider.name` value, for example "anthropic"."""
        ...

    async def complete(self, request: LLMRequest) -> LLMResponse:
        """Run one request. Raise `ProviderUnavailable` when retrying later may help, and
        `ProviderError` when it will not."""
        ...
