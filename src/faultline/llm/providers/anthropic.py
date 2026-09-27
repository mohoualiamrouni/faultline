"""Anthropic provider: the official async SDK, checked with the `/claude-api` skill on 2026-09-25.

- Structured output through `output_config.format` (`json_schema`), always (ADR 0003).
  `anthropic.transform_schema` moves the constraints the API does not enforce (`minLength`,
  `minimum`, `pattern`) into field descriptions; the gateway still validates them with pydantic
  and repairs once. The SDK (1.x, `lib/_parse/_transform.py`) also turns `const` into description
  text, which would leave the tag of a discriminated union (`tool: Literal["traces.get"]`)
  unconstrained, so every `const` is sent as a one-value `enum` first. A schema the SDK still
  cannot transform raises `OutputSchemaUnsupported` before anything is sent: no call goes out
  unconstrained.
- Prompt caching on the system prompt, which stays stable across an investigation. The API skips
  prompts below the model's minimum cacheable length, at no cost.
- Timeouts: the gateway's capped timeout is passed per request. The SDK retries 408, 409, 429, 5xx
  and connection errors `max_retries` times with backoff; the gateway's timeout bounds the total.
- Errors map to `ProviderTimeout`, `ProviderUnavailable` (retrying later may help) or
  `ProviderError`, with the status code and request id only. Response bodies can quote the prompt,
  so they never reach a message, and the SDK exception is not kept as the error's context.
"""

from typing import Any

import anthropic
import httpx2
from anthropic.types import Message, OutputConfigParam, Usage

from faultline.domain.errors import (
    OutputSchemaUnsupported,
    ProviderError,
    ProviderRejected,
    ProviderTimeout,
    ProviderUnavailable,
)
from faultline.llm.types import LLMRequest, LLMResponse, TokenUsage, open_schema_parts
from faultline.observability.logging import get_logger

PROVIDER_NAME = "anthropic"
API_BASE_URL = "https://api.anthropic.com"
MAX_RETRIES = 2
RETRYABLE_STATUS = frozenset({408, 409, 429})

log = get_logger(__name__)


class AnthropicProvider:
    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = API_BASE_URL,
        max_retries: int = MAX_RETRIES,
        http_client: httpx2.AsyncClient | None = None,
    ) -> None:
        # Key and base URL are explicit, so no other credential source (profile, auth token) and
        # no `ANTHROPIC_BASE_URL` can redirect prompts; the factory also refuses those variables.
        self._client = anthropic.AsyncAnthropic(
            api_key=api_key, base_url=base_url, max_retries=max_retries, http_client=http_client
        )
        self._attempts = max_retries + 1

    @property
    def name(self) -> str:
        return PROVIDER_NAME

    @property
    def attempts_per_call(self) -> int:
        return self._attempts

    async def complete(self, request: LLMRequest) -> LLMResponse:
        output_config: OutputConfigParam = {
            "format": {"type": "json_schema", "schema": strict_output_schema(request)}
        }
        failure: ProviderError
        try:
            message = await self._client.messages.create(
                model=request.model,
                max_tokens=request.max_output_tokens,
                system=[
                    {"type": "text", "text": request.system, "cache_control": {"type": "ephemeral"}}
                ],
                messages=[
                    {"role": message.role, "content": message.content}
                    for message in request.messages
                ],
                output_config=output_config,
                timeout=request.timeout_seconds,
            )
        except anthropic.AnthropicError as error:
            failure = _to_provider_error(error)
        else:
            return _to_response(message)
        # Raised outside the handler: the SDK error is not kept as `__context__`.
        raise failure


def strict_output_schema(request: LLMRequest) -> dict[str, Any]:
    """The output schema as structured outputs accept it, or `OutputSchemaUnsupported`.

    An open part (open map, untyped value) is refused before the SDK sees it: the SDK would close an
    open map to `{}` without an error, and the model could then only answer `{}`.
    """
    if open_schema_parts(request.output_schema):
        log.warning(
            "llm.output_schema_unsupported", provider=PROVIDER_NAME, output=request.output_name
        )
        raise OutputSchemaUnsupported(f"{request.output_name} has an open map or untyped value")
    try:
        return anthropic.transform_schema(consts_as_enums(dict(request.output_schema)))
    # The SDK raises ValueError on a node without a type, but any failure means the same thing.
    except Exception:  # noqa: BLE001
        log.warning(
            "llm.output_schema_unsupported", provider=PROVIDER_NAME, output=request.output_name
        )
    raise OutputSchemaUnsupported(
        f"{request.output_name} cannot be expressed as a structured output schema"
    )


def consts_as_enums(schema: dict[str, Any]) -> dict[str, Any]:
    """Copy of a JSON schema where every `const` keyword is a one-value `enum`. Pure.

    Only schema nodes are rewritten: the keys of `properties` and `$defs` are names, not keywords,
    so a property called `const` stays a property.
    """

    def convert(node: Any) -> Any:
        if not isinstance(node, dict):
            return node
        converted: dict[str, Any] = {}
        for key, value in node.items():
            if key in ("properties", "$defs") and isinstance(value, dict):
                converted[key] = {name: convert(child) for name, child in value.items()}
            elif key in ("items", "additionalProperties"):
                converted[key] = convert(value)
            elif key in ("anyOf", "oneOf", "allOf") and isinstance(value, list):
                converted[key] = [convert(variant) for variant in value]
            else:
                converted[key] = value
        if "const" in converted and "enum" not in converted:
            converted["enum"] = [converted.pop("const")]
        return converted

    result: dict[str, Any] = convert(schema)
    return result


def _to_provider_error(error: anthropic.AnthropicError) -> ProviderError:
    """Status code and request id only: a response body can quote the prompt."""
    if isinstance(error, anthropic.APITimeoutError):
        return ProviderTimeout(f"{PROVIDER_NAME}: request timed out")
    if isinstance(error, anthropic.APIConnectionError):
        return ProviderUnavailable(f"{PROVIDER_NAME}: connection failed")
    if isinstance(error, anthropic.APIStatusError):
        detail = f"{PROVIDER_NAME}: HTTP {error.status_code} (request {error.request_id})"
        if error.status_code in RETRYABLE_STATUS or error.status_code >= 500:
            return ProviderUnavailable(detail)
        return ProviderRejected(detail)
    return ProviderError(f"{PROVIDER_NAME}: {type(error).__name__}")


def _to_response(message: Message) -> LLMResponse:
    if message.stop_reason == "refusal":
        raise ProviderError(f"{PROVIDER_NAME}: the model declined (stop_reason refusal)")
    return LLMResponse(
        text="".join(block.text for block in message.content if block.type == "text"),
        usage=to_token_usage(message.usage),
        model=message.model,
        response_id=message.id,
        finish_reason=message.stop_reason,
        constrained=True,  # always strict structured outputs (module docstring)
    )


def to_token_usage(usage: Usage) -> TokenUsage:
    """Map Anthropic usage. `input_tokens` is uncached input; cache writes split by TTL. Pure."""
    written = usage.cache_creation_input_tokens or 0
    by_ttl = usage.cache_creation
    return TokenUsage(
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        cache_read_input_tokens=usage.cache_read_input_tokens or 0,
        # Without the TTL breakdown, a write is priced at the 5-minute rate (the default TTL).
        cache_write_5m_input_tokens=by_ttl.ephemeral_5m_input_tokens if by_ttl else written,
        cache_write_1h_input_tokens=by_ttl.ephemeral_1h_input_tokens if by_ttl else 0,
    )
