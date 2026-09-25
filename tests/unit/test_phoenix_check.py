import importlib.util
from types import ModuleType

from faultline.llm import semconv
from tests.unit.conftest import REPO_ROOT


def load() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "phoenix_check", REPO_ROOT / "deploy" / "llmops" / "phoenix_check.py"
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_flatten_restores_dotted_names() -> None:
    nested = {
        "gen_ai": {"usage": {"cache_write": {"input_tokens": 100}}},
        "llm.token_count.prompt": 5,
    }
    assert load().flatten(nested) == {
        "gen_ai.usage.cache_write.input_tokens": 100,
        "llm.token_count.prompt": 5,
    }


def test_watches_the_names_the_gateway_emits() -> None:
    watched = load().WATCHED
    assert semconv.GEN_AI_USAGE_CACHE_WRITE_INPUT_TOKENS in watched
    assert semconv.GEN_AI_USAGE_CACHE_READ_INPUT_TOKENS in watched
