"""The `evidence` table (SPEC 6.6), as SQLAlchemy Core metadata. The migration creates it; this
module is what queries use. Keep both in step (a test compares them)."""

from sqlalchemy import Column, DateTime, Index, MetaData, Table, Text, func
from sqlalchemy.dialects.postgresql import JSONB

metadata = MetaData()

evidence = Table(
    "evidence",
    metadata,
    Column("id", Text, primary_key=True),
    Column("tenant_id", Text, nullable=False, server_default="local"),
    Column("investigation_id", Text, nullable=False),
    Column("agent", Text, nullable=False),
    Column("tool", Text, nullable=False),
    Column("query_spec", JSONB, nullable=False),
    Column("backend", Text, nullable=False),
    Column("snapshot_id", Text, nullable=True),
    Column("digest", Text, nullable=False),
    Column("full_result_ref", Text, nullable=False),
    Column("full_result_sha256", Text, nullable=False),
    Column("redaction_version", Text, nullable=False),
    Column("outcome", Text, nullable=False),
    Column("call_key", Text, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("recorded_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Index("evidence_by_call", "tenant_id", "investigation_id", "call_key", "created_at"),
)
