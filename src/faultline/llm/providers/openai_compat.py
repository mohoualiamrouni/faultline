"""OpenAI-compatible provider for local endpoints (vLLM, llama.cpp server, Ollama), through the
official `openai` SDK with a `base_url`.

- Structured output through `response_format` `json_schema`, non-strict: OpenAI's strict mode
  requires every property to be required, which optional contract fields break, and local servers
  constrain decoding from the schema either way. The gateway validates and repairs. Because the
  schema is not strict, responses report `constrained=False`. An output schema with an open part
  (open map, untyped value) is refused before sending with `OutputSchemaUnsupported`, as in the
  Anthropic provider (ADR 0003).
- Usage: `prompt_tokens` includes cached tokens in this API, so uncached input is what remains
  after subtracting the cached and cache-write counts.
- Errors are mapped exactly as in the Anthropic provider: status code only, never the body.
"""

import httpx2
import openai
from openai.types import CompletionUsage
from openai.types.chat import (
    ChatCompletion,
    ChatCompletionAssistantMessageParam,
    ChatCompletionMessageParam,
    ChatCompletionSystemMessageParam,
    ChatCompletionUserMessageParam,
)
from openai.types.shared_params import ResponseFormatJSONSchema

from faultline.domain.errors import (
    OutputSchemaUnsupported,
    ProviderError,
    ProviderRejected,
    ProviderTimeout,
    ProviderUnavailable,
)
from faultline.llm.types import LLMRequest, LLMResponse, Message, TokenUsage, open_schema_parts

PROVIDER_NAME = "openai_compat"
MAX_RETRIES = 2
RETRYABLE_STATUS = frozenset({408, 409, 429})
# Local servers ignore the key, but the SDK requires one.
LOCAL_API_KEY = "not-needed"


class OpenAICompatProvider:
    def __init__(
        self,
        base_url: str,
        *,
        api_key: str = LOCAL_API_KEY,
        max_retries: int = MAX_RETRIES,
        http_client: httpx2.AsyncClient | None = None,
    ) -> None:
        # `OPENAI_ORG_ID`, `OPENAI_PROJECT_ID` and `OPENAI_CUSTOM_HEADERS` would still be read from
        # the environment and sent to the local server: the factory refuses them at startup.
        self._client = openai.AsyncOpenAI(
            base_url=base_url, api_key=api_key, max_retries=max_retries, http_client=http_client
        )
        self._attempts = max_retries + 1

    @property
    def name(self) -> str:
        return PROVIDER_NAME

    @property
    def attempts_per_call(self) -> int:
        return self._attempts

    async def complete(self, request: LLMRequest) -> LLMResponse:
        if open_schema_parts(request.output_schema):
            raise OutputSchemaUnsupported(f"{request.output_name} has an open map or untyped value")
        failure: ProviderError
        try:
            completion = await self._client.chat.completions.create(
                model=request.model,
                max_completion_tokens=request.max_output_tokens,
                messages=[
                    ChatCompletionSystemMessageParam(role="system", content=request.system),
                    *(_message(message) for message in request.messages),
                ],
                response_format=ResponseFormatJSONSchema(
                    type="json_schema",
                    json_schema={
                        "name": request.output_name,
                        "schema": dict(request.output_schema),
                        "strict": False,
                    },
                ),
                timeout=request.timeout_seconds,
            )
        except openai.OpenAIError as error:
            failure = _to_provider_error(error)
        else:
            return _to_response(completion)
        # Raised outside the handler: the SDK error is not kept as `__context__`.
        raise failure


def _to_provider_error(error: openai.OpenAIError) -> ProviderError:
    """Status code and request id only: a response body can quote the prompt."""
    if isinstance(error, openai.APITimeoutError):
        return ProviderTimeout(f"{PROVIDER_NAME}: request timed out")
    if isinstance(error, openai.APIConnectionError):
        return ProviderUnavailable(f"{PROVIDER_NAME}: connection failed")
    if isinstance(error, openai.APIStatusError):
        detail = f"{PROVIDER_NAME}: HTTP {error.status_code} (request {error.request_id})"
        if error.status_code in RETRYABLE_STATUS or error.status_code >= 500:
            return ProviderUnavailable(detail)
        return ProviderRejected(detail)
    return ProviderError(f"{PROVIDER_NAME}: {type(error).__name__}")


def _message(message: Message) -> ChatCompletionMessageParam:
    if message.role == "assistant":
        return ChatCompletionAssistantMessageParam(role="assistant", content=message.content)
    return ChatCompletionUserMessageParam(role="user", content=message.content)


def _to_response(completion: ChatCompletion) -> LLMResponse:
    if not completion.choices:
        raise ProviderError(f"{PROVIDER_NAME}: response has no choices")
    choice = completion.choices[0]
    return LLMResponse(
        text=choice.message.content or "",
        usage=to_token_usage(completion.usage),
        model=completion.model,
        response_id=completion.id,
        finish_reason=choice.finish_reason,
        constrained=False,
    )


def to_token_usage(usage: CompletionUsage | None) -> TokenUsage:
    """Map OpenAI-style usage, where `prompt_tokens` includes cached input. Pure."""
    if usage is None:
        return TokenUsage()
    details = usage.prompt_tokens_details
    cached = (details.cached_tokens or 0) if details else 0
    written = (details.cache_write_tokens or 0) if details else 0
    return TokenUsage(
        input_tokens=max(0, usage.prompt_tokens - cached - written),
        output_tokens=usage.completion_tokens,
        cache_read_input_tokens=cached,
        cache_write_5m_input_tokens=written,
    )
