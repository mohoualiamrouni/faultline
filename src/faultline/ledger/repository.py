"""The Postgres evidence sink: the `EvidenceSink` protocol over the `evidence` table and the
content store (SPEC 6.6). Rows are only inserted; the table's triggers refuse any change.

Every query is a SQLAlchemy Core statement with bound values. Each row belongs to a tenant
(`local` until M7), and every read filters by it.
"""

import asyncio
from typing import Any

from sqlalchemy import Select, insert, select
from sqlalchemy.engine import RowMapping
from sqlalchemy.ext.asyncio import AsyncEngine

from faultline.domain.contracts import Evidence, QuerySpec
from faultline.ledger.schema import evidence as table
from faultline.ledger.store import FileContentStore
from faultline.tools.evidence import call_key as compute_call_key

DEFAULT_TENANT = "local"
FIND_CANDIDATES = 20


class PostgresEvidenceSink:
    def __init__(
        self, engine: AsyncEngine, store: FileContentStore, tenant_id: str = DEFAULT_TENANT
    ) -> None:
        self._engine = engine
        self._store = store
        self._tenant = tenant_id

    async def store_full_result(self, data: bytes) -> str:
        return await asyncio.to_thread(self._store.put, data)

    async def full_result(self, reference: str) -> bytes:
        return await asyncio.to_thread(self._store.get, reference)

    async def append(self, evidence: Evidence, call_key: str) -> None:
        query = evidence.query
        async with self._engine.begin() as connection:
            await connection.execute(
                insert(table).values(
                    id=evidence.id,
                    tenant_id=self._tenant,
                    investigation_id=evidence.investigation_id,
                    agent=evidence.agent,
                    tool=query.tool,
                    query_spec=query.model_dump(mode="json"),
                    backend=query.backend,
                    snapshot_id=query.snapshot_id,
                    digest=evidence.digest,
                    full_result_ref=evidence.full_result_ref,
                    full_result_sha256=evidence.full_result_sha256,
                    redaction_version=evidence.redaction_version,
                    outcome=evidence.outcome,
                    call_key=call_key,
                    created_at=evidence.created_at,
                )
            )

    async def find(self, investigation_id: str, call_key: str) -> Evidence | None:
        """The latest row the server recorded for this query, whose own query really has this
        key: a row inserted with a borrowed `call_key` is ignored (dedupe poisoning, security
        review of slice 5)."""
        statement = (
            select(table)
            .where(
                table.c.tenant_id == self._tenant,
                table.c.investigation_id == investigation_id,
                table.c.call_key == call_key,
            )
            .order_by(table.c.recorded_at.desc(), table.c.id.desc())
            .limit(FIND_CANDIDATES)
        )
        async with self._engine.connect() as connection:
            rows = (await connection.execute(statement)).mappings().all()
        for row in rows:
            evidence = _evidence(row)
            if compute_call_key(evidence.query) == call_key:
                return evidence
        return None

    async def get(self, evidence_id: str) -> Evidence | None:
        statement = select(table).where(
            table.c.tenant_id == self._tenant, table.c.id == evidence_id
        )
        return await self._one(statement)

    async def _one(self, statement: Select[Any]) -> Evidence | None:
        async with self._engine.connect() as connection:
            row = (await connection.execute(statement)).mappings().first()
        return None if row is None else _evidence(row)


def _evidence(row: RowMapping) -> Evidence:
    return Evidence(
        id=row["id"],
        investigation_id=row["investigation_id"],
        agent=row["agent"],
        query=QuerySpec.model_validate(row["query_spec"]),
        digest=row["digest"],
        full_result_ref=row["full_result_ref"],
        full_result_sha256=row["full_result_sha256"],
        redaction_version=row["redaction_version"],
        outcome=row["outcome"],
        created_at=row["created_at"],
    )
