"""Live gateway test (CLAUDE.md rule 7): one paid call to the fast tier. Run with `make test-live`.

Skipped when `ANTHROPIC_API_KEY` is not set. Hard cap: 0.05 USD per run (M0 plan). Each call record
is appended to `data/live/cost-log.jsonl` (gitignored), so the spend of every run is on disk.
"""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from faultline.config.models import load_config
from faultline.config.settings import Settings
from faultline.domain.contracts import Budget, Hypothesis
from faultline.llm.budgets import BudgetTracker
from faultline.llm.factory import build_gateway
from faultline.prompts_loader import load_prompt
from faultline.security.sanitize import sanitize

REPO_ROOT = Path(__file__).resolve().parents[2]
COST_LOG = REPO_ROOT / "data" / "live" / "cost-log.jsonl"
MAX_USD = 0.05
ALERT = (
    "HighErrorRate: service checkout, 5xx ratio 38% over 5m (threshold 5%). "
    "Recent change: payment client timeout lowered from 5s to 500ms at 12:04 UTC."
)

settings = Settings(config_dir=REPO_ROOT / "config")


@pytest.mark.live
@pytest.mark.skipif(settings.anthropic_api_key is None, reason="ANTHROPIC_API_KEY is not set")
async def test_fast_tier_returns_validated_object() -> None:
    config = load_config(settings)
    gateway = build_gateway(settings, config, prompts_dir=REPO_ROOT / "prompts")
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
    result = await gateway.structured(
        load_prompt("gateway/probe", REPO_ROOT / "prompts"),
        {"alert": sanitize(ALERT)},
        output=Hypothesis,
        agent="live-test",
        budget=budget,
        investigation_id=f"live-{datetime.now(UTC):%Y%m%dT%H%M%SZ}",
    )

    COST_LOG.parent.mkdir(parents=True, exist_ok=True)
    with COST_LOG.open("a", encoding="utf-8") as log:
        for call in result.calls:
            log.write(call.model_dump_json() + "\n")

    assert isinstance(result.value, Hypothesis)
    assert result.value.suspect_service
    assert result.usd > 0
    assert result.usage.total_tokens > 0
    assert float(result.usd) <= MAX_USD
    assert result.calls[-1].tier == "fast"
