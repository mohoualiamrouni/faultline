"""Security review of slice 5: the ledger's guarantees hold in the database itself."""

import json
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine

from faultline.ledger.repository import PostgresEvidenceSink
from faultline.telemetry.replay.backend import ReplayBackend
from faultline.tools.catalog import default_registry
from faultline.tools.evidence import call_key
from tests.fixtures import synthetic_snapshot as fixture
from tests.integration.conftest import APP_ROLE
from tests.unit.tools.conftest import TOOL_CALLS, call, make_context

pytestmark = pytest.mark.integration


async def _one_row(sink: PostgresEvidenceSink) -> str:
    backend = ReplayBackend.open(fixture.SNAPSHOTS_DIR, fixture.SNAPSHOT_ID)
    result = await default_registry().call(
        make_context(backend, sink), call(TOOL_CALLS["topology_graph"])
    )
    return result.evidence_id


async def _refused(engine: AsyncEngine, *statements: str) -> None:
    """The last statement fails; the transaction, and any SET LOCAL in it, is rolled back."""
    async with engine.connect() as connection:
        transaction = await connection.begin()
        for statement in statements[:-1]:
            await connection.execute(text(statement))
        with pytest.raises(DBAPIError):
            await connection.execute(text(statements[-1]))
        await transaction.rollback()


async def test_replication_role_does_not_turn_the_triggers_off(
    sink: PostgresEvidenceSink, engine: AsyncEngine
) -> None:
    await _one_row(sink)
    # The owner here is a superuser; ENABLE ALWAYS keeps the triggers on in replica mode.
    await _refused(engine, "SET LOCAL session_replication_role = replica",
                   "UPDATE evidence SET digest = 'poisoned'")  # fmt: skip


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE evidence SET digest = 'x'",
        "DELETE FROM evidence",
        "TRUNCATE evidence",
        "ALTER TABLE evidence DISABLE TRIGGER USER",
        "DROP TRIGGER evidence_no_update_or_delete ON evidence",
        "SET session_replication_role = replica",
        "DROP TABLE evidence",
    ],
)
async def test_the_application_role_can_only_read_and_append(
    sink: PostgresEvidenceSink, engine: AsyncEngine, statement: str
) -> None:
    await _one_row(sink)
    await _refused(engine, f"SET LOCAL ROLE {APP_ROLE}", statement)
    async with engine.begin() as connection:
        await connection.execute(text(f"SET LOCAL ROLE {APP_ROLE}"))
        assert (await connection.execute(text("SELECT count(*) FROM evidence"))).scalar() == 1


async def test_the_server_stamps_recorded_at_and_refuses_future_rows(
    sink: PostgresEvidenceSink, engine: AsyncEngine
) -> None:
    evidence_id = await _one_row(sink)
    async with engine.connect() as connection:
        recorded = (await connection.execute(
            text("SELECT recorded_at FROM evidence WHERE id = :id"), {"id": evidence_id}
        )).scalar()  # fmt: skip
    assert isinstance(recorded, datetime)
    assert abs(recorded - datetime.now(UTC)) < timedelta(minutes=1)
    stored = await sink.get(evidence_id)
    assert stored is not None
    await _refused(engine, _insert(stored, created_at="2999-01-01T00:00:00Z", suffix="1"))


async def test_a_row_with_a_borrowed_call_key_does_not_win_the_lookup(
    sink: PostgresEvidenceSink, engine: AsyncEngine
) -> None:
    evidence_id = await _one_row(sink)
    stored = await sink.get(evidence_id)
    assert stored is not None
    key = call_key(stored.query)
    other = await _one_row_for(sink, "topology_neighbors")
    poisoned = await sink.get(other)
    assert poisoned is not None
    async with engine.begin() as connection:  # a later row claiming the first query's key
        await connection.execute(text(_insert(poisoned, key=key, suffix="2")))
    found = await sink.find("inv-1", key)
    assert found is not None
    assert found.id == evidence_id


async def _one_row_for(sink: PostgresEvidenceSink, name: str) -> str:
    backend = ReplayBackend.open(fixture.SNAPSHOTS_DIR, fixture.SNAPSHOT_ID)
    result = await default_registry().call(make_context(backend, sink), call(TOOL_CALLS[name]))
    return result.evidence_id


@pytest.mark.parametrize(
    ("column", "value"),
    [
        ("full_result_ref", "'cas:sha256:" + "0" * 64 + "'"),  # names another blob
        ("backend", "'live'"),  # disagrees with query_spec
        ("tool", "'metrics.compare'"),
        ("snapshot_id", "'another-case'"),
    ],
)
async def test_rows_must_agree_with_their_query_and_hash(
    sink: PostgresEvidenceSink, engine: AsyncEngine, column: str, value: str
) -> None:
    stored = await sink.get(await _one_row(sink))
    assert stored is not None
    await _refused(engine, _insert(stored, suffix="3", override=(column, value)))


def _insert(
    evidence: object,
    *,
    created_at: str | None = None,
    key: str | None = None,
    suffix: str,
    override: tuple[str, str] | None = None,
) -> str:
    from faultline.domain.contracts import Evidence

    assert isinstance(evidence, Evidence)
    # The copy's id differs from the original's in its last character. An id that already ends
    # in `suffix` (1 in 32 ULIDs) gets another character, or the insert would fail on the
    # primary key instead of on what the test checks (CI run 38072990703).
    last = suffix if evidence.id[-1] != suffix else ("0" if suffix != "0" else "1")
    values = {
        "id": f"'{evidence.id[:-1]}{last}'",
        "investigation_id": f"'{evidence.investigation_id}'",
        "agent": "'cli'",
        "tool": f"'{evidence.query.tool}'",
        "query_spec": "'" + json.dumps(evidence.query.model_dump(mode="json")) + "'::jsonb",
        "backend": f"'{evidence.query.backend}'",
        "snapshot_id": f"'{evidence.query.snapshot_id}'",
        "digest": "'d'",
        "full_result_ref": f"'{evidence.full_result_ref}'",
        "full_result_sha256": f"'{evidence.full_result_sha256}'",
        "redaction_version": "'2'",
        "outcome": "'ok'",
        "call_key": f"'{key or call_key(evidence.query)}'",
        "created_at": f"'{created_at or evidence.created_at.isoformat()}'",
    }
    if override:
        values[override[0]] = override[1]
    # Values come from our own Evidence objects and test constants, never from outside input.
    columns, literals = ", ".join(values), ", ".join(values.values())
    return f"INSERT INTO evidence ({columns}) VALUES ({literals})"  # noqa: S608
