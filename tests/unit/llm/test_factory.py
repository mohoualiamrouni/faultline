import logging

import pytest
from pydantic import AnyHttpUrl, SecretStr

from faultline.config.models import load_config
from faultline.config.settings import Settings
from faultline.domain.errors import ConfigError
from faultline.llm.factory import (
    FORBIDDEN_SDK_VARIABLES,
    build_gateway,
    build_providers,
    check_sdk_environment,
)
from faultline.llm.providers.anthropic import AnthropicProvider
from faultline.llm.providers.openai_compat import OpenAICompatProvider
from faultline.observability.logging import QUIET_LOGGERS, configure_logging
from tests.unit.conftest import REPO_ROOT


def settings(**overrides: object) -> Settings:
    return Settings(_env_file=None, config_dir=REPO_ROOT / "config").model_copy(update=overrides)


@pytest.mark.parametrize("variable", sorted(FORBIDDEN_SDK_VARIABLES))
def test_forbidden_sdk_variables_refuse_to_start(variable: str) -> None:
    with pytest.raises(ConfigError, match=f"unset {variable}"):
        check_sdk_environment({variable: "set"})
    check_sdk_environment({variable: ""})


def test_forbidden_list_covers_redirects_and_debug_logs() -> None:
    assert {"ANTHROPIC_LOG", "OPENAI_LOG", "ANTHROPIC_BASE_URL", "OPENAI_ORG_ID"} <= set(
        FORBIDDEN_SDK_VARIABLES
    )


def test_providers_are_built_only_when_configured() -> None:
    assert build_providers(settings()) == {}
    both = build_providers(
        settings(
            anthropic_api_key=SecretStr("sk-ant-test-0000000000"),
            local_llm_base_url=AnyHttpUrl("http://llm.local:8000/v1"),
        )
    )
    assert isinstance(both["anthropic"], AnthropicProvider)
    assert isinstance(both["openai_compat"], OpenAICompatProvider)


def test_build_gateway_checks_the_environment() -> None:
    config = load_config(settings())
    with pytest.raises(ConfigError, match="ANTHROPIC_LOG"):
        build_gateway(
            settings(),
            config,
            prompts_dir=REPO_ROOT / "prompts",
            environ={"ANTHROPIC_LOG": "debug"},
        )
    build_gateway(settings(), config, prompts_dir=REPO_ROOT / "prompts", environ={})


def test_sdk_loggers_stay_at_warning_even_at_debug() -> None:
    root = logging.getLogger()
    saved = root.handlers[:], root.level
    try:
        configure_logging(logging.DEBUG)
        for name in QUIET_LOGGERS:
            assert logging.getLogger(name).getEffectiveLevel() == logging.WARNING
        # Child loggers inherit it, including the real HTTP stack names.
        assert logging.getLogger("httpcore2.http11").getEffectiveLevel() >= logging.WARNING
        assert logging.getLogger("anthropic._base_client").getEffectiveLevel() >= logging.WARNING
    finally:
        root.handlers, root.level = saved
