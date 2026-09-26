"""Check how Phoenix reads the gateway's GenAI span attributes (M0 plan, risk 12). No paid API.

Runs one real gateway call with FakeLLM (usage with cache reads and writes), exports its spans to
Phoenix over OTLP/HTTP, and reads them back through Phoenix's REST API
(`GET /v1/projects/default/spans`, filtered by trace id). For each token attribute it prints the
raw attribute Faultline sent (for example `gen_ai.usage.cache_write.input_tokens`, the current
conventions) and the OpenInference attribute Phoenix derived from it (for example
`llm.token_count.prompt_details.cache_write`), which its token columns and cost use.

Phoenix 20.15.0 is locked on opentelemetry-semantic-conventions 0.64b0 and derives the cache write
count from `gen_ai.usage.cache_creation.input_tokens` only, so the gateway emits both names during a
migration window. This script confirms live that Phoenix's cache write column fills.
"""

import asyncio
import json
import sys
import time
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from opentelemetry.trace import format_trace_id
from pydantic import AnyHttpUrl

from faultline.config.models import load_config
from faultline.config.settings import Settings
from faultline.domain.contracts import Budget, FaultCategory, Hypothesis
from faultline.llm.budgets import BudgetTracker
from faultline.llm.fake import FakeLLM
from faultline.llm.gateway import LLMGateway
from faultline.llm.types import TokenUsage
from faultline.observability.tracing import build_tracer_provider
from faultline.prompts_loader import load_prompt
from faultline.security.sanitize import sanitize

PHOENIX = "http://127.0.0.1:6006"
ROOT = Path(__file__).resolve().parents[2]
WATCHED = (
    "gen_ai.usage.input_tokens",
    "gen_ai.usage.cache_read.input_tokens",
    "gen_ai.usage.cache_write.input_tokens",
    "gen_ai.usage.cache_creation.input_tokens",
    "llm.token_count.prompt",
    "llm.token_count.prompt_details.cache_read",
    "llm.token_count.prompt_details.cache_write",
)
USAGE = TokenUsage(
    input_tokens=1000,
    output_tokens=200,
    cache_read_input_tokens=500,
    cache_write_5m_input_tokens=100,
)


def flatten(attributes: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    """Phoenix may return attributes nested by dotted segment; flatten them back. Pure."""
    flat: dict[str, Any] = {}
    for key, value in attributes.items():
        name = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict):
            flat |= flatten(value, name)
        else:
            flat[name] = value
    return flat


async def emit() -> str:
    provider = build_tracer_provider(AnyHttpUrl(PHOENIX))
    tracer = provider.get_tracer("faultline.phoenix_check")
    settings = Settings(_env_file=None, config_dir=ROOT / "config")
    answer = Hypothesis(
        id="h1",
        statement="phoenix check",
        suspect_service="checkout",
        fault_category=FaultCategory.UNKNOWN,
        prior_logodds=0.0,
    ).model_dump_json()
    gateway = LLMGateway(
        load_config(settings),
        {"anthropic": FakeLLM([answer], usage=USAGE)},
        prompts_dir=ROOT / "prompts",
        tracer=tracer,
    )
    budget = BudgetTracker(
        Budget(
            max_llm_calls=1, max_tool_calls=1, max_tokens=100_000, max_usd=1.0, max_wall_seconds=60
        ),
        datetime.now(UTC),
    )
    with tracer.start_as_current_span("phoenix-check") as root:
        await gateway.structured(
            load_prompt("gateway/probe", ROOT / "prompts"),
            {"alert": sanitize("phoenix check")},
            output=Hypothesis,
            agent="phoenix-check",
            budget=budget,
            investigation_id="phoenix-check",
        )
        trace_id = format_trace_id(root.get_span_context().trace_id)
    provider.force_flush()
    provider.shutdown()
    return trace_id


def fetch_spans(trace_id: str) -> list[dict[str, Any]]:
    url = f"{PHOENIX}/v1/projects/default/spans?trace_id={trace_id}&limit=10"
    with urllib.request.urlopen(url, timeout=5) as response:  # noqa: S310 (fixed loopback URL)
        data: list[dict[str, Any]] = json.load(response)["data"]
    return data


def main() -> int:
    trace_id = asyncio.run(emit())
    print(f"trace {trace_id} exported to {PHOENIX}; open the Phoenix UI, project 'default'")
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        chat = [span for span in fetch_spans(trace_id) if span.get("name", "").startswith("chat ")]
        if chat:
            attributes = flatten(chat[0].get("attributes", {}))
            for name in WATCHED:
                print(f"  {name}: {attributes.get(name, 'absent')}")
            return 0
        time.sleep(2)
    print("no chat span arrived in Phoenix within 30 s", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
