"""ADR 0003 acceptance: every prompt's output model is sent with constrained decoding.

Three checks per prompt under `prompts/`: its output model has no open part (open map or untyped
value), the Anthropic provider turns its schema into an `output_config` (which runs
`anthropic.transform_schema`), and the gateway records `constrained_decoding=True`. The SDK is
reached only through the provider (CLAUDE.md rule 1).
"""

import json
from datetime import UTC, datetime

import httpx2
import pytest

from faultline.config.models import load_config
from faultline.config.settings import Settings
from faultline.domain.contracts import Budget, FaultCategory, Hypothesis
from faultline.llm.budgets import BudgetTracker
from faultline.llm.gateway import LLMGateway
from faultline.llm.providers.anthropic import AnthropicProvider
from faultline.llm.types import LLMRequest, Message, open_schema_parts
from faultline.observability.tracing import build_tracer_provider
from faultline.prompts_loader import Prompt, load_all_prompts
from faultline.security.sanitize import sanitize
from tests.unit.conftest import REPO_ROOT

PROMPTS_DIR = REPO_ROOT / "prompts"
PROMPTS = load_all_prompts(PROMPTS_DIR)
T0 = datetime(2026, 9, 27, 12, 0, tzinfo=UTC)
HYPOTHESIS = Hypothesis(
    id="h1",
    statement="payment returns errors to checkout",
    suspect_service="payment",
    fault_category=FaultCategory.CODE_ERROR,
    prior_logodds=0.5,
)


def answer(text: str) -> dict[str, object]:
    return {
        "id": "msg_01",
        "type": "message",
        "role": "assistant",
        "model": "claude-haiku-4-5-20251001",
        "content": [{"type": "text", "text": text}],
        "stop_reason": "end_turn",
        "stop_sequence": None,
        "usage": {"input_tokens": 100, "output_tokens": 20},
    }


def mocked_provider(text: str) -> tuple[AnthropicProvider, list[httpx2.Request]]:
    seen: list[httpx2.Request] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, json=answer(text))

    client = httpx2.AsyncClient(transport=httpx2.MockTransport(handle))
    return AnthropicProvider("sk-ant-test-0000000000", max_retries=0, http_client=client), seen


def test_the_repository_has_prompts() -> None:
    assert "gateway/probe" in PROMPTS


@pytest.mark.parametrize("prompt", PROMPTS.values(), ids=lambda prompt: prompt.id)
def test_no_open_part_in_prompt_output_models(prompt: Prompt) -> None:
    assert open_schema_parts(prompt.output_model.model_json_schema()) == []


@pytest.mark.parametrize("prompt", PROMPTS.values(), ids=lambda prompt: prompt.id)
async def test_every_prompt_output_model_transforms(prompt: Prompt) -> None:
    provider, seen = mocked_provider("{}")
    request = LLMRequest(
        model="claude-haiku-4-5-20251001",
        system="system",
        messages=(Message(role="user", content="user"),),
        max_output_tokens=256,
        timeout_seconds=5.0,
        output_name=prompt.output_model.__name__,
        output_schema=prompt.output_model.model_json_schema(),
    )
    response = await provider.complete(request)
    sent = json.loads(seen[0].content)["output_config"]["format"]
    assert sent["type"] == "json_schema"
    assert sent["schema"]["additionalProperties"] is False
    assert response.constrained is True


async def test_gateway_records_constrained_decoding_for_the_probe() -> None:
    provider, _ = mocked_provider(HYPOTHESIS.model_dump_json())
    config = load_config(Settings(_env_file=None, config_dir=REPO_ROOT / "config"))
    tracer = build_tracer_provider(None).get_tracer("test")
    gateway = LLMGateway(
        config, {"anthropic": provider}, prompts_dir=PROMPTS_DIR, tracer=tracer, clock=lambda: T0
    )
    limits = Budget(
        max_llm_calls=4, max_tool_calls=4, max_tokens=100_000, max_usd=0.5, max_wall_seconds=60
    )
    result = await gateway.structured(
        PROMPTS["gateway/probe"],
        {"alert": sanitize("checkout error rate above 5% for 5m")},
        output=Hypothesis,
        agent="triage",
        budget=BudgetTracker(limits, T0, clock=lambda: T0),
        investigation_id="inv-1",
    )
    assert result.value == HYPOTHESIS
    assert [call.constrained_decoding for call in result.calls] == [True]
