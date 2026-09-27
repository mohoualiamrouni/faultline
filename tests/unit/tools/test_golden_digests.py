"""Golden digests: each tool's digest on the synthetic snapshot, byte for byte.

A digest change is a behavior change the investigating agents will see, so it must be reviewed.
After an intended change, regenerate with
`FAULTLINE_UPDATE_GOLDEN=1 uv run pytest tests/unit/tools/test_golden_digests.py` and read the diff.
"""

import os
from pathlib import Path

import pytest

from faultline.tools.evidence import InMemoryEvidenceSink
from faultline.tools.registry import ToolContext, ToolRegistry
from tests.unit.tools.conftest import TOOL_CALLS, call, make_context

GOLDEN = Path(__file__).parent / "golden"
UPDATE = os.environ.get("FAULTLINE_UPDATE_GOLDEN") == "1"


@pytest.mark.parametrize("name", sorted(TOOL_CALLS))
async def test_digest_matches_golden(
    registry: ToolRegistry, context: ToolContext, name: str
) -> None:
    result = await registry.call(context, call(TOOL_CALLS[name]))
    path = GOLDEN / f"{name}.txt"
    if UPDATE:
        path.write_text(result.digest + "\n", encoding="utf-8")
    assert path.exists(), f"no golden file for {name}; run with FAULTLINE_UPDATE_GOLDEN=1"
    assert result.digest + "\n" == path.read_text(encoding="utf-8")


@pytest.mark.parametrize("name", sorted(TOOL_CALLS))
async def test_the_same_call_gives_the_same_digest_and_hash(
    registry: ToolRegistry, context: ToolContext, name: str
) -> None:
    first_sink, second_sink = InMemoryEvidenceSink(), InMemoryEvidenceSink()
    fresh = ToolRegistry(handlers=registry.handlers, allowlists=registry.allowlists)
    first = await registry.call(make_context(context.backend, first_sink), call(TOOL_CALLS[name]))
    second = await fresh.call(make_context(context.backend, second_sink), call(TOOL_CALLS[name]))
    assert first.digest == second.digest
    assert first_sink.rows[0].full_result_sha256 == second_sink.rows[0].full_result_sha256
