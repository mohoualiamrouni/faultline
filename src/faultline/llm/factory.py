"""Build the gateway and its providers from settings and configuration.

A provider is built only when it can work: Anthropic when `ANTHROPIC_API_KEY` is set, the
OpenAI-compatible one when `FAULTLINE_LOCAL_LLM_BASE_URL` is set. A tier whose provider is missing
fails with `ConfigError` when it is first called, not at startup, so commands that use no model
run without keys.

The factory refuses to start when an environment variable would make an SDK leak prompts or send
them elsewhere (`FORBIDDEN_SDK_VARIABLES`): the SDKs read these even when arguments are explicit.
"""

import os
from collections.abc import Mapping
from pathlib import Path

from opentelemetry.trace import Tracer

from faultline.config.models import FaultlineConfig
from faultline.config.settings import Settings
from faultline.domain.errors import ConfigError
from faultline.llm.gateway import LLMGateway
from faultline.llm.provider import LLMProvider
from faultline.llm.providers.anthropic import AnthropicProvider
from faultline.llm.providers.openai_compat import OpenAICompatProvider
from faultline.prompts_loader import DEFAULT_PROMPTS_DIR

FORBIDDEN_SDK_VARIABLES: dict[str, str] = {
    "ANTHROPIC_LOG": "SDK debug logs print request bodies (prompt text)",
    "OPENAI_LOG": "SDK debug logs print request bodies (prompt text)",
    "ANTHROPIC_BASE_URL": "it could redirect prompts and the API key to another host",
    "ANTHROPIC_CUSTOM_HEADERS": "it adds headers to every request",
    "OPENAI_CUSTOM_HEADERS": "it adds headers to every request",
    "OPENAI_BASE_URL": "the local tier's URL comes from FAULTLINE_LOCAL_LLM_BASE_URL only",
    "OPENAI_ORG_ID": "it is sent to the local server as a header",
    "OPENAI_PROJECT_ID": "it is sent to the local server as a header",
}


def check_sdk_environment(environ: Mapping[str, str]) -> None:
    """Raise `ConfigError` naming every forbidden SDK variable that is set. Pure."""
    if active := [name for name in FORBIDDEN_SDK_VARIABLES if environ.get(name)]:
        reasons = "; ".join(f"{name}: {FORBIDDEN_SDK_VARIABLES[name]}" for name in active)
        raise ConfigError(f"unset {', '.join(active)} ({reasons})")


def build_providers(settings: Settings) -> dict[str, LLMProvider]:
    providers: dict[str, LLMProvider] = {}
    if settings.anthropic_api_key is not None:
        providers["anthropic"] = AnthropicProvider(settings.require("anthropic_api_key"))
    if settings.local_llm_base_url is not None:
        providers["openai_compat"] = OpenAICompatProvider(str(settings.local_llm_base_url))
    return providers


def build_gateway(
    settings: Settings,
    config: FaultlineConfig,
    *,
    prompts_dir: Path = DEFAULT_PROMPTS_DIR,
    tracer: Tracer | None = None,
    environ: Mapping[str, str] | None = None,
) -> LLMGateway:
    check_sdk_environment(os.environ if environ is None else environ)
    return LLMGateway(config, build_providers(settings), prompts_dir=prompts_dir, tracer=tracer)
