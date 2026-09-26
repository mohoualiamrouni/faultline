from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from faultline.config.models import PricingConfig, load_config
from faultline.config.settings import Settings
from faultline.domain.errors import ConfigError
from faultline.llm.pricing import cost_usd
from faultline.llm.types import TokenUsage
from tests.unit.conftest import REPO_ROOT

PRICING: PricingConfig = load_config(
    Settings(_env_file=None, config_dir=REPO_ROOT / "config")
).pricing
MODELS = sorted(PRICING.models)
FIELDS = sorted(TokenUsage.model_fields)
counts = st.integers(0, 10_000_000)
usages = st.builds(TokenUsage, **dict.fromkeys(FIELDS, counts))


def test_haiku_cost_by_hand() -> None:
    usage = TokenUsage(
        input_tokens=1000,
        output_tokens=200,
        cache_read_input_tokens=500,
        cache_write_5m_input_tokens=100,
        cache_write_1h_input_tokens=10,
    )
    # 1000 x 1.00 + 200 x 5.00 + 500 x 0.10 + 100 x 1.25 + 10 x 2.00, per million tokens.
    assert cost_usd("claude-haiku-4-5-20251001", usage, PRICING) == Decimal("0.002195")


def test_unknown_model_raises() -> None:
    with pytest.raises(ConfigError, match="no price"):
        cost_usd("gpt-unknown", TokenUsage(), PRICING)


@given(model=st.sampled_from(MODELS), usage=usages)
def test_cost_is_non_negative(model: str, usage: TokenUsage) -> None:
    assert cost_usd(model, usage, PRICING) >= 0


@given(model=st.sampled_from(MODELS), first=usages, second=usages)
def test_cost_is_additive(model: str, first: TokenUsage, second: TokenUsage) -> None:
    total = cost_usd(model, first + second, PRICING)
    assert total == cost_usd(model, first, PRICING) + cost_usd(model, second, PRICING)


@given(model=st.sampled_from(MODELS), usage=usages, field=st.sampled_from(FIELDS), extra=counts)
def test_cost_is_monotonic_in_each_token_type(
    model: str, usage: TokenUsage, field: str, extra: int
) -> None:
    more = usage.model_copy(update={field: getattr(usage, field) + extra})
    assert cost_usd(model, more, PRICING) >= cost_usd(model, usage, PRICING)
