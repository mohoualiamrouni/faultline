"""Environment settings (SPEC 14).

Values come, in order of precedence, from keyword arguments, process environment, the `.env` file in
the working directory, then the defaults below. Secrets are `SecretStr`: they never appear in reprs,
logs or `faultline config show`. A missing secret is only an error when something needs it
(`Settings.require`), so commands that do not call a provider or sign an approval run without one.
"""

from pathlib import Path
from typing import Literal

from pydantic import AnyHttpUrl, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from faultline.domain.errors import ConfigError

ENV_PREFIX = "FAULTLINE_"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix=ENV_PREFIX,
        env_file=".env",
        env_file_encoding="utf-8",
        env_ignore_empty=True,  # `KEY=` as copied from .env.example means unset
        extra="ignore",
        frozen=True,
    )

    env: Literal["dev", "ci", "prod"] = "dev"
    mode: Literal["live", "replay"] = "replay"
    config_dir: Path = Path("config")
    cases_dir: Path = Path("data/cases")
    evidence_dir: Path = Path("data/evidence")  # full results, content-addressed (SPEC 6.6)
    # Total budget of the evidence directory, compressed bytes (security review of slice 5).
    evidence_max_bytes: int = Field(default=1024 * 1024 * 1024, gt=0)

    # Stores (local compose defaults, deploy/compose/core.yml).
    # The application connects as `faultline_app` (read and append only); migrations connect as
    # the owner (security review of M1 slice 5).
    database_url: SecretStr = SecretStr(
        "postgresql://faultline_app:faultline_app@localhost:5432/faultline"
    )
    migration_database_url: SecretStr = SecretStr(
        "postgresql://faultline:faultline@localhost:5432/faultline"
    )
    redis_url: str = "redis://localhost:6379/0"

    # Model providers. Tier overrides replace the model id of that tier in config/models.yaml.
    anthropic_api_key: SecretStr | None = Field(default=None, validation_alias="ANTHROPIC_API_KEY")
    local_llm_base_url: AnyHttpUrl | None = None
    model_fast: str | None = None
    model_reasoning: str | None = None
    model_judge: str | None = None

    # Cost caps in USD. The investigation cap overrides `max_usd` in config/budgets.yaml.
    max_usd_per_investigation: float = Field(default=0.50, gt=0)
    eval_max_usd: float = Field(default=25.0, gt=0)

    # Live backends of the OpenTelemetry Demo, as published on the host by the demo overlay.
    prometheus_url: AnyHttpUrl = Field(
        default=AnyHttpUrl("http://localhost:9090"), validation_alias="PROMETHEUS_URL"
    )
    # The demo serves Jaeger's query API under its `base_path` (`src/jaeger/config.yml`).
    jaeger_url: AnyHttpUrl = Field(
        default=AnyHttpUrl("http://localhost:16686/jaeger/ui"), validation_alias="JAEGER_URL"
    )
    opensearch_url: AnyHttpUrl = Field(
        default=AnyHttpUrl("http://localhost:9200"), validation_alias="OPENSEARCH_URL"
    )
    flagd_url: AnyHttpUrl = Field(
        default=AnyHttpUrl("http://localhost:8013"), validation_alias="FLAGD_URL"
    )
    # Read by `faultline snapshot record` for `alerts.json` (API v2, Alertmanager v0.34.1).
    alertmanager_url: AnyHttpUrl = Field(
        default=AnyHttpUrl("http://localhost:9093"), validation_alias="ALERTMANAGER_URL"
    )
    # flagd's sync service (native gRPC, plaintext), the only API that returns flag definitions.
    flagd_sync_address: str = Field(
        default="localhost:8015",
        pattern=r"^[A-Za-z0-9.-]{1,253}:[0-9]{1,5}$",
        validation_alias="FLAGD_SYNC_ADDRESS",
    )

    # Self-telemetry: OTLP over HTTP to Phoenix. Unset means no exporter.
    otlp_endpoint: AnyHttpUrl | None = None

    # Security. Required by the approval and webhook paths only.
    approval_hmac_secret: SecretStr | None = None
    webhook_secret: SecretStr | None = None
    # The `faultline-telemetry` MCP server (M1 slice 8): it refuses to start without a token of at
    # least 32 characters, and answers 401 to a request that does not carry it.
    mcp_token: SecretStr | None = None
    mcp_port: int = Field(default=8765, ge=1024, le=65535)

    hf_token: SecretStr | None = Field(default=None, validation_alias="HF_TOKEN")

    def require(self, field: str) -> str:
        """Return the value of secret `field`, or raise `ConfigError` naming its variable."""
        if field not in type(self).model_fields:
            raise ConfigError(f"unknown setting: {field}")
        value = getattr(self, field)
        if not isinstance(value, SecretStr) or not value.get_secret_value():
            raise ConfigError(f"{env_var_name(field)} is not set")
        return value.get_secret_value()


def env_var_name(field: str) -> str:
    """The environment variable that sets `field`."""
    alias = Settings.model_fields[field].validation_alias
    return alias if isinstance(alias, str) else f"{ENV_PREFIX}{field.upper()}"
