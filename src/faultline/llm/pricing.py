"""Cost of a call from `config/pricing.yaml` (SPEC 6.2)."""

from decimal import Decimal

from faultline.config.models import PricingConfig
from faultline.domain.errors import ConfigError
from faultline.llm.types import TokenUsage

_PER_MILLION = Decimal(1_000_000)


def cost_usd(model: str, usage: TokenUsage, pricing: PricingConfig) -> Decimal:
    """USD cost of `usage` on `model`, each token type at its own price. Pure."""
    price = pricing.models.get(model)
    if price is None:
        raise ConfigError(f"no price for model {model!r} in pricing.yaml")
    total = (
        usage.input_tokens * price.input
        + usage.output_tokens * price.output
        + usage.cache_read_input_tokens * price.cache_read
        + usage.cache_write_5m_input_tokens * price.cache_write_5m
        + usage.cache_write_1h_input_tokens * price.cache_write_1h
    )
    return total / _PER_MILLION
