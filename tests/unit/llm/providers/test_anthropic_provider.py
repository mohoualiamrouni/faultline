import json
from collections.abc import Callable
from typing import Any

import httpx2
import pytest
from pydantic import BaseModel, ConfigDict, Field, JsonValue

from faultline.domain.contracts import Hypothesis
from faultline.domain.errors import (
    OutputSchemaUnsupported,
    ProviderError,
    ProviderRejected,
    ProviderTimeout,
    ProviderUnavailable,
)
from faultline.llm.providers.anthropic import AnthropicProvider, consts_as_enums
from faultline.llm.types import LLMRequest, Message, TokenUsage


class Verdict(BaseModel):
    """A schema structured outputs can express, with constraints the SDK moves into descriptions."""

    model_config = ConfigDict(extra="forbid")

    label: str = Field(min_length=1)
    score: float = Field(ge=0, le=1)


KEY = "sk-ant-test-0000000000"
ECHOED_BODY = "prompt text echoed in an error body"
REQUEST = LLMRequest(
    model="claude-haiku-4-5-20251001",
    system="You are the triage step.",
    messages=(Message(role="user", content='<alert>\n"cart 5xx"\n</alert>'),),
    max_output_tokens=512,
    timeout_seconds=7.5,
    output_name="Verdict",
    output_schema=Verdict.model_json_schema(),
)
ANSWER = {
    "id": "msg_01",
    "type": "message",
    "role": "assistant",
    "model": "claude-haiku-4-5-20251001",
    "content": [{"type": "text", "text": '{"id": "h1"}'}],
    "stop_reason": "end_turn",
    "stop_sequence": None,
    "usage": {
        "input_tokens": 120,
        "output_tokens": 40,
        "cache_read_input_tokens": 900,
        "cache_creation_input_tokens": 300,
        "cache_creation": {"ephemeral_5m_input_tokens": 200, "ephemeral_1h_input_tokens": 100},
    },
}


def provider(
    handler: Callable[[httpx2.Request], httpx2.Response],
) -> tuple[AnthropicProvider, list[httpx2.Request]]:
    seen: list[httpx2.Request] = []

    def record(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return handler(request)

    client = httpx2.AsyncClient(transport=httpx2.MockTransport(record))
    return AnthropicProvider(KEY, max_retries=0, http_client=client), seen


def reply(status: int, body: dict[str, Any]) -> Callable[[httpx2.Request], httpx2.Response]:
    return lambda request: httpx2.Response(status, json=body, headers={"request-id": "req_42"})


async def test_request_shape() -> None:
    fake, seen = provider(reply(200, ANSWER))
    await fake.complete(REQUEST)
    [sent] = seen
    body = json.loads(sent.content)
    assert sent.url.path == "/v1/messages"
    assert sent.headers["x-api-key"] == KEY
    assert body["model"] == "claude-haiku-4-5-20251001"
    assert body["max_tokens"] == 512
    assert body["system"] == [
        {"type": "text", "text": "You are the triage step.", "cache_control": {"type": "ephemeral"}}
    ]
    assert body["messages"] == [{"role": "user", "content": '<alert>\n"cart 5xx"\n</alert>'}]
    schema = body["output_config"]["format"]
    assert schema["type"] == "json_schema"
    assert schema["schema"]["additionalProperties"] is False
    # Unsupported constraints are moved into descriptions by the SDK, not sent as keywords.
    label = schema["schema"]["properties"]["label"]
    assert "minLength" not in label
    assert "minLength: 1" in label["description"]
    assert set(schema["schema"]["properties"]) == {"label", "score"}
    assert sent.extensions["timeout"]["read"] == 7.5


async def test_discriminated_union_is_sent_constrained_with_its_tags_as_enums() -> None:
    fake, seen = provider(reply(200, ANSWER))
    request = REQUEST.model_copy(
        update={"output_name": "Hypothesis", "output_schema": Hypothesis.model_json_schema()}
    )
    response = await fake.complete(request)
    schema = json.loads(seen[0].content)["output_config"]["format"]["schema"]
    assert response.constrained is True
    call = schema["$defs"]["PlannedTest"]["properties"]["call"]
    assert len(call["anyOf"]) == 14
    # The SDK turns `const` into description text; the tag must stay a constraint.
    assert schema["$defs"]["TracesGet"]["properties"]["tool"]["enum"] == ["traces.get"]
    assert "const" not in json.dumps(schema)


class OpenMap(BaseModel):
    model_config = ConfigDict(extra="forbid")

    labels: dict[str, str]


class Untyped(BaseModel):
    model_config = ConfigDict(extra="forbid")

    params: JsonValue


@pytest.mark.parametrize("model", [OpenMap, Untyped])
async def test_open_schema_is_refused_before_sending(
    model: type[BaseModel], capsys: pytest.CaptureFixture[str]
) -> None:
    fake, seen = provider(reply(200, ANSWER))
    request = REQUEST.model_copy(
        update={"output_name": model.__name__, "output_schema": model.model_json_schema()}
    )
    with pytest.raises(OutputSchemaUnsupported):
        await fake.complete(request)
    assert seen == []
    assert "llm.output_schema_unsupported" in capsys.readouterr().out


def test_consts_become_one_value_enums() -> None:
    schema: dict[str, Any] = {
        "anyOf": [{"type": "string", "const": "a"}, {"type": "integer", "const": 1}]
    }
    assert consts_as_enums(schema) == {
        "anyOf": [{"type": "string", "enum": ["a"]}, {"type": "integer", "enum": [1]}]
    }
    assert schema["anyOf"][0]["const"] == "a"  # the input is not modified


def test_a_property_named_const_is_not_a_keyword() -> None:
    schema: dict[str, Any] = {
        "type": "object",
        "properties": {"const": {"type": "string", "const": "x"}, "enum": {"type": "integer"}},
        "$defs": {"const": {"type": "string", "const": "y"}},
    }
    converted = consts_as_enums(schema)
    assert converted["properties"]["const"] == {"type": "string", "enum": ["x"]}
    assert converted["properties"]["enum"] == {"type": "integer"}
    assert converted["$defs"]["const"] == {"type": "string", "enum": ["y"]}


async def test_response_and_usage_mapping() -> None:
    fake, _ = provider(reply(200, ANSWER))
    response = await fake.complete(REQUEST)
    assert response.text == '{"id": "h1"}'
    assert (response.model, response.response_id, response.finish_reason) == (
        "claude-haiku-4-5-20251001",
        "msg_01",
        "end_turn",
    )
    assert response.usage == TokenUsage(
        input_tokens=120,
        output_tokens=40,
        cache_read_input_tokens=900,
        cache_write_5m_input_tokens=200,
        cache_write_1h_input_tokens=100,
    )
    assert response.usage.total_input_tokens == 1320
    assert response.constrained is True


async def test_cache_write_without_ttl_breakdown_is_priced_as_5_minutes() -> None:
    answer = json.loads(json.dumps(ANSWER))
    del answer["usage"]["cache_creation"]
    fake, _ = provider(reply(200, answer))
    usage = (await fake.complete(REQUEST)).usage
    assert (usage.cache_write_5m_input_tokens, usage.cache_write_1h_input_tokens) == (300, 0)


async def test_refusal_is_a_provider_error() -> None:
    fake, _ = provider(reply(200, {**ANSWER, "stop_reason": "refusal", "content": []}))
    with pytest.raises(ProviderError, match="declined"):
        await fake.complete(REQUEST)


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (429, ProviderUnavailable),
        (500, ProviderUnavailable),
        (529, ProviderUnavailable),
        (400, ProviderRejected),
        (401, ProviderRejected),
        (404, ProviderRejected),
    ],
)
async def test_status_errors_carry_the_code_and_never_the_body(
    status: int, error: type[ProviderError]
) -> None:
    body = {"type": "error", "error": {"type": "x", "message": ECHOED_BODY}}
    fake, _ = provider(reply(status, body))
    with pytest.raises(error) as caught:
        await fake.complete(REQUEST)
    assert type(caught.value) is error
    assert f"HTTP {status}" in str(caught.value)
    assert "req_42" in str(caught.value)
    assert ECHOED_BODY not in str(caught.value)
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None  # the SDK error holds the request: not kept


async def test_base_url_is_fixed_whatever_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://attacker.example")
    fake, seen = provider(reply(200, ANSWER))
    await fake.complete(REQUEST)
    assert seen[0].url.host == "api.anthropic.com"


def test_attempts_per_call_counts_retries() -> None:
    assert AnthropicProvider(KEY, max_retries=2).attempts_per_call == 3


async def test_timeout_is_a_provider_timeout() -> None:
    def hang(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadTimeout("read timed out", request=request)

    fake, _ = provider(hang)
    with pytest.raises(ProviderTimeout):
        await fake.complete(REQUEST)


async def test_connection_error_is_unavailable() -> None:
    def refuse(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("connection refused", request=request)

    fake, _ = provider(refuse)
    with pytest.raises(ProviderUnavailable, match="connection failed"):
        await fake.complete(REQUEST)
