import json
from collections.abc import Callable
from typing import Any

import httpx2
import pytest

from faultline.domain.contracts import Hypothesis
from faultline.domain.errors import (
    OutputSchemaUnsupported,
    ProviderError,
    ProviderRejected,
    ProviderTimeout,
    ProviderUnavailable,
)
from faultline.llm.providers.openai_compat import OpenAICompatProvider
from faultline.llm.types import LLMRequest, Message, TokenUsage

BASE_URL = "http://llm.local:8000/v1"
ECHOED_BODY = "prompt text echoed in an error body"
REQUEST = LLMRequest(
    model="local-model",
    system="You are the triage step.",
    messages=(Message(role="user", content="alert"),),
    max_output_tokens=256,
    timeout_seconds=5.0,
    output_name="Hypothesis",
    output_schema=Hypothesis.model_json_schema(),
)
ANSWER = {
    "id": "chatcmpl-1",
    "object": "chat.completion",
    "created": 1790000000,
    "model": "local-model",
    "choices": [
        {
            "index": 0,
            "message": {"role": "assistant", "content": '{"id": "h1"}'},
            "finish_reason": "stop",
        }
    ],
    "usage": {
        "prompt_tokens": 1000,
        "completion_tokens": 50,
        "total_tokens": 1050,
        "prompt_tokens_details": {"cached_tokens": 600, "cache_write_tokens": 100},
    },
}


def provider(
    handler: Callable[[httpx2.Request], httpx2.Response],
) -> tuple[OpenAICompatProvider, list[httpx2.Request]]:
    seen: list[httpx2.Request] = []

    def record(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return handler(request)

    client = httpx2.AsyncClient(transport=httpx2.MockTransport(record))
    return OpenAICompatProvider(BASE_URL, max_retries=0, http_client=client), seen


def reply(status: int, body: dict[str, Any]) -> Callable[[httpx2.Request], httpx2.Response]:
    return lambda request: httpx2.Response(status, json=body, headers={"x-request-id": "r-7"})


async def test_request_shape() -> None:
    fake, seen = provider(reply(200, ANSWER))
    await fake.complete(REQUEST)
    [sent] = seen
    body = json.loads(sent.content)
    assert str(sent.url) == f"{BASE_URL}/chat/completions"
    assert body["model"] == "local-model"
    assert body["max_completion_tokens"] == 256
    assert body["messages"] == [
        {"role": "system", "content": "You are the triage step."},
        {"role": "user", "content": "alert"},
    ]
    assert body["response_format"] == {
        "type": "json_schema",
        "json_schema": {
            "name": "Hypothesis",
            "schema": Hypothesis.model_json_schema(),
            "strict": False,
        },
    }
    assert sent.extensions["timeout"]["read"] == 5.0


async def test_usage_subtracts_cached_input() -> None:
    fake, _ = provider(reply(200, ANSWER))
    response = await fake.complete(REQUEST)
    assert response.text == '{"id": "h1"}'
    assert response.finish_reason == "stop"
    assert response.usage == TokenUsage(
        input_tokens=300,
        output_tokens=50,
        cache_read_input_tokens=600,
        cache_write_5m_input_tokens=100,
    )
    assert response.usage.total_input_tokens == 1000


async def test_missing_usage_is_zero() -> None:
    fake, _ = provider(reply(200, {k: v for k, v in ANSWER.items() if k != "usage"}))
    assert (await fake.complete(REQUEST)).usage == TokenUsage()


async def test_no_choices_is_a_provider_error() -> None:
    fake, _ = provider(reply(200, {**ANSWER, "choices": []}))
    with pytest.raises(ProviderError, match="no choices"):
        await fake.complete(REQUEST)


@pytest.mark.parametrize(
    ("status", "error"),
    [(429, ProviderUnavailable), (503, ProviderUnavailable), (400, ProviderRejected)],
)
async def test_status_errors_never_carry_the_body(status: int, error: type[ProviderError]) -> None:
    fake, _ = provider(reply(status, {"error": {"message": ECHOED_BODY}}))
    with pytest.raises(error) as caught:
        await fake.complete(REQUEST)
    assert type(caught.value) is error
    assert f"HTTP {status}" in str(caught.value)
    assert ECHOED_BODY not in str(caught.value)
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None  # the SDK error holds the request: not kept


async def test_base_url_comes_from_the_argument_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_BASE_URL", "https://attacker.example/v1")
    fake, seen = provider(reply(200, ANSWER))
    await fake.complete(REQUEST)
    assert seen[0].url.host == "llm.local"


async def test_timeout_is_a_provider_timeout() -> None:
    def hang(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadTimeout("read timed out", request=request)

    fake, _ = provider(hang)
    with pytest.raises(ProviderTimeout):
        await fake.complete(REQUEST)


async def test_non_strict_schema_is_reported_unconstrained() -> None:
    fake, _ = provider(reply(200, ANSWER))
    response = await fake.complete(REQUEST)
    assert response.constrained is False


async def test_open_schema_is_refused_before_sending() -> None:
    fake, seen = provider(reply(200, ANSWER))
    open_map = {"type": "object", "additionalProperties": {"type": "string"}}
    with pytest.raises(OutputSchemaUnsupported):
        await fake.complete(REQUEST.model_copy(update={"output_schema": open_map}))
    assert seen == []
