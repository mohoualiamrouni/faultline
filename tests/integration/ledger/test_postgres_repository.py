"""The evidence table: migrations, append-only triggers, round trips, dedupe lookups."""

from datetime import timedelta

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from faultline.ledger import db
from faultline.ledger.repository import PostgresEvidenceSink
from faultline.ledger.schema import evidence as table
from faultline.tools.catalog import default_registry
from faultline.tools.evidence import call_key
from faultline.tools.registry import ToolContext
from tests.fixtures import synthetic_snapshot as fixture
from tests.unit.tools.conftest import TOOL_CALLS, call, make_context

pytestmark = pytest.mark.integration


@pytest.fixture
def context(sink: PostgresEvidenceSink) -> ToolContext:
    from faultline.telemetry.replay.backend import ReplayBackend

    backend = ReplayBackend.open(fixture.SNAPSHOTS_DIR, fixture.SNAPSHOT_ID)
    return make_context(backend, sink)


async def test_migration_creates_the_table_the_code_expects(engine: AsyncEngine) -> None:
    async with engine.connect() as connection:
        columns = await connection.run_sync(
            lambda sync: {c["name"] for c in inspect(sync).get_columns("evidence")}
        )
    assert columns == {column.name for column in table.columns}


async def test_round_trip_and_dedupe_lookup(
    sink: PostgresEvidenceSink, context: ToolContext
) -> None:
    result = await default_registry().call(context, call(TOOL_CALLS["metrics_compare"]))
    stored = await sink.get(result.evidence_id)
    assert stored is not None
    assert stored.digest == result.digest
    assert stored.created_at.utcoffset() == timedelta(0)
    assert await sink.find("inv-1", call_key(stored.query)) == stored
    again = await default_registry().call(context, call(TOOL_CALLS["metrics_compare"]))
    assert again.stats.repeated
    assert again.evidence_id == result.evidence_id


@pytest.mark.parametrize(
    "statement",
    ["UPDATE evidence SET digest = 'x'", "DELETE FROM evidence", "TRUNCATE evidence"],
)
async def test_the_table_is_append_only(
    sink: PostgresEvidenceSink, context: ToolContext, engine: AsyncEngine, statement: str
) -> None:
    await default_registry().call(context, call(TOOL_CALLS["topology_graph"]))
    with pytest.raises(DBAPIError, match="append-only"):
        async with engine.begin() as connection:
            await connection.execute(text(statement))
    async with engine.connect() as connection:
        assert (await connection.execute(text("SELECT count(*) FROM evidence"))).scalar() == 1


async def test_constraints_refuse_malformed_rows(engine: AsyncEngine) -> None:
    with pytest.raises(IntegrityError):
        async with engine.begin() as connection:
            await connection.execute(text(
                "INSERT INTO evidence (id, investigation_id, agent, tool, query_spec, backend,"
                " digest, full_result_ref, full_result_sha256, redaction_version, outcome,"
                " call_key, created_at) VALUES ('../x', 'i', 'a', 't', '{}', 'live', 'd',"
                " 'file:/etc/passwd', 'x', '1', 'ok', 'k', now())"))  # fmt: skip


async def test_downgrade_and_upgrade_again(engine: AsyncEngine) -> None:
    await db.downgrade(engine)
    async with engine.connect() as connection:
        tables = await connection.run_sync(lambda sync: inspect(sync).get_table_names())
    assert "evidence" not in tables
    await db.upgrade(engine)
