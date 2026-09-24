"""Schemas and loader for `config/models.yaml`, `config/pricing.yaml` and `config/budgets.yaml`.

`load_config` validates the three files, applies the environment overrides from `Settings` (tier
model ids, the per-investigation USD cap), and checks that every model a tier can call has a price,
so a missing price fails at startup instead of on the first call.
"""

from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, Literal, Self, get_args

import yaml
from pydantic import AnyHttpUrl, BaseModel, ConfigDict, Field, ValidationError, model_validator

from faultline.config.settings import Settings
from faultline.domain.contracts import Budget
from faultline.domain.errors import ConfigError

TierName = Literal["fast", "reasoning", "judge", "local"]
TIERS: tuple[TierName, ...] = get_args(TierName)
UsdPerMillion = Annotated[Decimal, Field(ge=0)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ModelTier(_Strict):
    provider: Literal["anthropic", "openai_compat"]
    model: Annotated[str, Field(min_length=1)]
    fallback: str | None = None  # used from M3 (ADR 0001)
    max_output_tokens: Annotated[int, Field(gt=0)]
    timeout_seconds: Annotated[float, Field(gt=0)]


class ModelsConfig(_Strict):
    tiers: dict[TierName, ModelTier]

    @model_validator(mode="after")
    def _every_tier_defined(self) -> Self:
        if missing := sorted(set(TIERS) - self.tiers.keys()):
            raise ValueError(f"tiers missing from models.yaml: {missing}")
        return self


class ModelPrice(_Strict):
    """USD per million tokens, by token type."""

    input: UsdPerMillion
    output: UsdPerMillion
    cache_write_5m: UsdPerMillion
    cache_write_1h: UsdPerMillion
    cache_read: UsdPerMillion


class PricingConfig(_Strict):
    currency: Literal["USD"]
    source_url: AnyHttpUrl
    verified_on: date
    models: dict[str, ModelPrice]


class BudgetsConfig(_Strict):
    investigation: Budget


class FaultlineConfig(_Strict):
    models: ModelsConfig
    pricing: PricingConfig
    budgets: BudgetsConfig

    @model_validator(mode="after")
    def _every_callable_model_priced(self) -> Self:
        callable_models = {tier.model for tier in self.models.tiers.values()} | {
            tier.fallback for tier in self.models.tiers.values() if tier.fallback
        }
        if unpriced := sorted(callable_models - self.pricing.models.keys()):
            raise ValueError(f"models without a price in pricing.yaml: {unpriced}")
        return self


def _read_yaml(path: Path) -> Any:
    try:
        with path.open(encoding="utf-8") as handle:
            return yaml.safe_load(handle)
    except FileNotFoundError as error:
        raise ConfigError(f"config file not found: {path}") from error
    except yaml.YAMLError as error:
        raise ConfigError(f"invalid YAML in {path}: {error}") from error


def load_config(settings: Settings) -> FaultlineConfig:
    """Load and cross-check the YAML configuration, with environment overrides applied."""
    directory = settings.config_dir
    raw_models = _read_yaml(directory / "models.yaml")
    raw_pricing = _read_yaml(directory / "pricing.yaml")
    raw_budgets = _read_yaml(directory / "budgets.yaml")
    try:
        models = ModelsConfig.model_validate(raw_models)
        overrides = {
            "fast": settings.model_fast,
            "reasoning": settings.model_reasoning,
            "judge": settings.model_judge,
        }
        tiers = {
            name: tier.model_copy(update={"model": overrides[name]})
            if overrides.get(name)
            else tier
            for name, tier in models.tiers.items()
        }
        budgets = BudgetsConfig.model_validate(raw_budgets)
        investigation = budgets.investigation.model_copy(
            update={"max_usd": settings.max_usd_per_investigation}
        )
        return FaultlineConfig.model_validate(
            {
                "models": ModelsConfig(tiers=tiers),
                "pricing": PricingConfig.model_validate(raw_pricing),
                "budgets": BudgetsConfig(investigation=investigation),
            }
        )
    except ValidationError as error:
        # Field paths and messages only, never the offending input values.
        problems = "; ".join(
            f"{'.'.join(str(part) for part in detail['loc'])}: {detail['msg']}"
            for detail in error.errors(
                include_url=False, include_input=False, include_context=False
            )
        )
        raise ConfigError(f"invalid configuration in {directory}: {problems}") from error
