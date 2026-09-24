import json
import re
from decimal import Decimal
from pathlib import Path

import pytest
import yaml
from pydantic import SecretStr
from typer.testing import CliRunner

from faultline.cli import app
from faultline.config.models import TIERS, load_config
from faultline.config.settings import Settings, env_var_name
from faultline.domain.errors import ConfigError
from tests.unit.conftest import REPO_ROOT

CONFIG_DIR = REPO_ROOT / "config"
SECRET = "sk-test-do-not-print-0123456789"  # noqa: S105 (fake value)


def settings(**overrides: object) -> Settings:
    """Settings from the process environment only, with the repository's config directory."""
    return Settings(_env_file=None, config_dir=CONFIG_DIR).model_copy(update=overrides)


def test_defaults_match_spec() -> None:
    current = settings()
    assert current.env == "dev"
    assert current.mode == "replay"
    assert current.max_usd_per_investigation == 0.50
    assert current.eval_max_usd == 25.0
    assert current.anthropic_api_key is None
    assert current.otlp_endpoint is None


def test_prefixed_and_unprefixed_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAULTLINE_MODE", "live")
    monkeypatch.setenv("PROMETHEUS_URL", "http://prometheus:9090")
    monkeypatch.setenv("ANTHROPIC_API_KEY", SECRET)
    current = settings()
    assert current.mode == "live"
    assert str(current.prometheus_url) == "http://prometheus:9090/"
    assert current.require("anthropic_api_key") == SECRET


def test_dotenv_file_is_read(tmp_path: Path) -> None:
    env_file = tmp_path / "custom.env"
    env_file.write_text("FAULTLINE_ENV=ci\nHF_TOKEN=hf_x\n", encoding="utf-8")
    current = Settings(_env_file=env_file)
    assert current.env == "ci"
    assert current.require("hf_token") == "hf_x"


def test_env_override_of_tier_model(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAULTLINE_MODEL_REASONING", "claude-opus-5")
    config = load_config(settings())
    assert config.models.tiers["reasoning"].model == "claude-opus-5"
    assert config.models.tiers["fast"].model == "claude-haiku-4-5-20251001"


def test_override_to_unpriced_model_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAULTLINE_MODEL_FAST", "claude-unknown-1")
    with pytest.raises(ConfigError, match=r"without a price.*claude-unknown-1"):
        load_config(settings())


def test_usd_cap_overrides_budget_file(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAULTLINE_MAX_USD_PER_INVESTIGATION", "0.05")
    assert load_config(settings()).budgets.investigation.max_usd == 0.05


def test_missing_secret_raises_only_when_required() -> None:
    current = settings()
    with pytest.raises(ConfigError, match="FAULTLINE_APPROVAL_HMAC_SECRET is not set"):
        current.require("approval_hmac_secret")
    with pytest.raises(ConfigError, match="ANTHROPIC_API_KEY is not set"):
        current.require("anthropic_api_key")


def test_empty_secret_counts_as_missing() -> None:
    with pytest.raises(ConfigError, match="not set"):
        settings(webhook_secret=SecretStr("")).require("webhook_secret")


def test_repo_config_loads_with_every_tier_priced() -> None:
    config = load_config(settings())
    assert set(config.models.tiers) == set(TIERS)
    for tier in config.models.tiers.values():
        assert tier.model in config.pricing.models


def test_cache_prices_follow_the_documented_multipliers() -> None:
    # 5-minute writes are 1.25x input and 1-hour writes 2x input (pricing page, verified_on).
    for name, price in load_config(settings()).pricing.models.items():
        assert price.cache_write_5m == price.input * Decimal("1.25"), name
        assert price.cache_write_1h == price.input * 2, name


def test_missing_config_file_raises_config_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="not found"):
        load_config(settings(config_dir=tmp_path))


def test_missing_tier_rejected(tmp_path: Path) -> None:
    for name in ("pricing.yaml", "budgets.yaml"):
        (tmp_path / name).write_text((CONFIG_DIR / name).read_text(), encoding="utf-8")
    models = yaml.safe_load((CONFIG_DIR / "models.yaml").read_text())
    del models["tiers"]["judge"]
    (tmp_path / "models.yaml").write_text(yaml.safe_dump(models), encoding="utf-8")
    with pytest.raises(ConfigError, match="judge"):
        load_config(settings(config_dir=tmp_path))


def test_config_show_masks_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", SECRET)
    monkeypatch.setenv("FAULTLINE_WEBHOOK_SECRET", SECRET)
    monkeypatch.setenv("FAULTLINE_DATABASE_URL", f"postgresql://u:{SECRET}@db/x")
    monkeypatch.setenv("FAULTLINE_CONFIG_DIR", str(CONFIG_DIR))
    result = CliRunner().invoke(app, ["config", "show"])
    assert result.exit_code == 0, result.output
    assert SECRET not in result.output
    shown = json.loads(result.output)
    assert shown["settings"]["anthropic_api_key"] == "**********"
    assert shown["config"]["models"]["tiers"]["fast"]["model"] == "claude-haiku-4-5-20251001"


def test_env_example_lists_every_setting() -> None:
    text = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
    listed = set(re.findall(r"^([A-Z][A-Z0-9_]*)=", text, flags=re.MULTILINE))
    expected = {env_var_name(field) for field in Settings.model_fields}
    assert listed == expected


def test_env_example_loads_as_an_env_file() -> None:
    current = Settings(_env_file=REPO_ROOT / ".env.example")
    assert current.anthropic_api_key is None
    assert current.local_llm_base_url is None
    assert str(current.otlp_endpoint) == "http://localhost:6006/"


def test_config_show_does_not_echo_invalid_values(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAULTLINE_OTLP_ENDPOINT", f"not a url {SECRET}")
    monkeypatch.setenv("FAULTLINE_CONFIG_DIR", str(CONFIG_DIR))
    result = CliRunner().invoke(app, ["config", "show"])
    assert result.exit_code == 1
    assert "otlp_endpoint" in result.output
    assert SECRET not in result.output


def test_config_error_does_not_echo_invalid_values(tmp_path: Path) -> None:
    for name in ("models.yaml", "pricing.yaml"):
        (tmp_path / name).write_text((CONFIG_DIR / name).read_text(), encoding="utf-8")
    (tmp_path / "budgets.yaml").write_text(
        f"investigation:\n  max_llm_calls: {SECRET}\n", encoding="utf-8"
    )
    with pytest.raises(ConfigError, match="max_llm_calls") as caught:
        load_config(settings(config_dir=tmp_path))
    assert SECRET not in str(caught.value)
