"""Build the gateway and its providers from settings and configuration.

A provider is built only when it can work: Anthropic when `ANTHROPIC_API_KEY` is set, the
OpenAI-compatible one when `FAULTLINE_LOCAL_LLM_BASE_URL` is set. A tier whose provider is missing
fails with `ConfigError` when it is first called, not at startup, so commands that use no model
run without keys.

The factory refuses to start when `ANTHROPIC_LOG` or `OPENAI_LOG` is set: SDK debug logging prints
request bodies, which hold prompt text (CLAUDE.md rule 5).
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

SDK_DEBUG_VARIABLES = ("ANTHROPIC_LOG", "OPENAI_LOG")


def check_sdk_logging(environ: Mapping[str, str]) -> None:
    """Raise `ConfigError` if an SDK debug-logging variable is set. Pure."""
    if active := [name for name in SDK_DEBUG_VARIABLES if environ.get(name)]:
        raise ConfigError(
            f"unset {', '.join(active)}: SDK debug logs print request bodies (prompt text)"
        )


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
    check_sdk_logging(os.environ if environ is None else environ)
    return LLMGateway(config, build_providers(settings), prompts_dir=prompts_dir, tracer=tracer)
