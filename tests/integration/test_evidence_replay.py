"""M1 acceptance: every tool call writes an evidence row, and replaying the row's `QuerySpec`
reproduces `full_result_sha256` (M1 plan, acceptance criterion 3)."""

import pytest

from faultline.ledger.repository import PostgresEvidenceSink
from faultline.telemetry.replay.backend import ReplayBackend
from faultline.tools.catalog import TELEMETRY_TOOLS, default_registry
from faultline.tools.evidence import sha256_hex
from tests.fixtures import synthetic_snapshot as fixture
from tests.unit.tools.conftest import TOOL_CALLS, call, make_context

pytestmark = pytest.mark.integration


async def test_every_tool_call_writes_evidence_that_replays(sink: PostgresEvidenceSink) -> None:
    backend = ReplayBackend.open(fixture.SNAPSHOTS_DIR, fixture.SNAPSHOT_ID)
    registry = default_registry()
    context = make_context(backend, sink)
    tools = {TOOL_CALLS[name]["tool"] for name in TOOL_CALLS}
    assert tools == set(TELEMETRY_TOOLS)  # one call per v1 tool
    for name, payload in sorted(TOOL_CALLS.items()):
        result = await registry.call(context, call(payload))
        row = await sink.get(result.evidence_id)
        assert row is not None, name
        assert row.outcome == "ok", name
        stored = await sink.full_result(row.full_result_ref)
        assert sha256_hex(stored) == row.full_result_sha256, name
        fresh = ReplayBackend.open(fixture.SNAPSHOTS_DIR, fixture.SNAPSHOT_ID)
        assert (
            sha256_hex(await default_registry().recompute(row, fresh)) == row.full_result_sha256
        ), name
