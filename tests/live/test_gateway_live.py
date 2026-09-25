"""Live gateway test (CLAUDE.md rule 7): one paid call to the fast tier. Run with `make test-live`.

Skipped when `ANTHROPIC_API_KEY` is not set. Budget cap: 0.05 USD, and the worst case of the whole
run stays under it: SDK retries are off for this test (`max_retries=0`) and the fast tier's output
is capped at 1,024 tokens (the probe answer is about 300). Worst case measured on 2026-09-25: 0.0129
USD for the first call plus 0.0219 USD for the repair turn, 0.035 USD in total. Without these two
settings it would be 0.073 USD. Retries stay on everywhere else. A typical run costs under 0.01
USD. Every call record and a budget summary are appended to `data/live/cost-log.jsonl`
(gitignored), on failure too.
"""

import json
import os
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from faultline.config.models import ModelsConfig, load_config
from faultline.config.settings import Settings
from faultline.domain.contracts import Budget, Hypothesis
from faultline.llm.budgets import BudgetTracker
from faultline.llm.factory import check_sdk_environment
from faultline.llm.gateway import LLMGateway
from faultline.llm.providers.anthropic import AnthropicProvider
from faultline.llm.types import CallRecord, StructuredOutputFailed
from faultline.prompts_loader import load_prompt
from faultline.security.sanitize import sanitize

REPO_ROOT = Path(__file__).resolve().parents[2]
COST_LOG = REPO_ROOT / "data" / "live" / "cost-log.jsonl"
MAX_USD = 0.05
MAX_OUTPUT_TOKENS = 1024
ALERT = (
    "HighErrorRate: service checkout, 5xx ratio 38% over 5m (threshold 5%). "
    "Recent change: payment client timeout lowered from 5s to 500ms at 12:04 UTC."
)

settings = Settings(config_dir=REPO_ROOT / "config")


@pytest.mark.live
@pytest.mark.skipif(settings.anthropic_api_key is None, reason="ANTHROPIC_API_KEY is not set")
async def test_fast_tier_returns_validated_object() -> None:
    check_sdk_environment(os.environ)
    config = load_config(settings)
    fast = config.models.tiers["fast"].model_copy(update={"max_output_tokens": MAX_OUTPUT_TOKENS})
    config = config.model_copy(
        update={"models": ModelsConfig(tiers={**config.models.tiers, "fast": fast})}
    )
    provider = AnthropicProvider(settings.require("anthropic_api_key"), max_retries=0)
    gateway = LLMGateway(config, {"anthropic": provider}, prompts_dir=REPO_ROOT / "prompts")
    budget = BudgetTracker(
        Budget(
            max_llm_calls=2,
            max_tool_calls=1,
            max_tokens=20_000,
            max_usd=MAX_USD,
            max_wall_seconds=120,
        ),
        datetime.now(UTC),
    )
    investigation_id = f"live-{datetime.now(UTC):%Y%m%dT%H%M%SZ}"
    calls: tuple[CallRecord, ...] = ()
    outcome = "error"
    try:
        result = await gateway.structured(
            load_prompt("gateway/probe", REPO_ROOT / "prompts"),
            {"alert": sanitize(ALERT)},
            output=Hypothesis,
            agent="live-test",
            budget=budget,
            investigation_id=investigation_id,
        )
        calls, outcome = result.calls, "ok"
    except StructuredOutputFailed as failed:
        calls, outcome = failed.calls, "validation_failed"
        raise
    finally:
        # Written whatever happened: money spent on a failed run is recorded too. The budget line
        # carries what the call records cannot (a timed-out call is charged its worst case).
        COST_LOG.parent.mkdir(parents=True, exist_ok=True)
        with COST_LOG.open("a", encoding="utf-8") as log:
            for call in calls:
                log.write(call.model_dump_json() + "\n")
            summary = {
                "investigation_id": investigation_id,
                "outcome": outcome,
                "budget_usage": budget.usage().model_dump(mode="json"),
            }
            log.write(json.dumps(summary) + "\n")

    assert isinstance(result.value, Hypothesis)
    assert result.value.suspect_service
    assert result.usd > 0
    assert result.usage.total_tokens > 0
    assert float(result.usd) <= MAX_USD
    assert result.calls[-1].tier == "fast"
    assert all(call.reserved_usd <= Decimal(str(MAX_USD)) for call in result.calls)
