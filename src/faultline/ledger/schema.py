"""The `evidence` (SPEC 6.6) and `change_events` tables, as SQLAlchemy Core metadata. The
migrations create them; this module is what queries use. Keep both in step (a test compares
them)."""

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

change_events = Table(
    "change_events",
    metadata,
    Column("id", Text, primary_key=True),
    Column("tenant_id", Text, nullable=False, server_default="local"),
    Column("kind", Text, nullable=False),
    Column("target", Text, nullable=False),
    Column("service", Text, nullable=True),
    Column("description", Text, nullable=False),
    Column("author", Text, nullable=True),
    Column("ts_earliest", DateTime(timezone=True), nullable=False),
    Column("ts_latest", DateTime(timezone=True), nullable=False),
    Column("observed_at", DateTime(timezone=True), nullable=False),
    Column("recorded_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Index("change_events_by_time", "tenant_id", "ts_latest", "id"),
)
