"""Evidence table, append-only (SPEC 6.6).

Revision ID: 0001
Revises:
Create Date: 2026-09-27
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

FUTURE_SKEW_SECONDS = 300


def upgrade() -> None:
    op.create_table(
        "evidence",
        sa.Column("id", sa.Text, primary_key=True),
        sa.Column("tenant_id", sa.Text, nullable=False, server_default="local"),
        sa.Column("investigation_id", sa.Text, nullable=False),
        sa.Column("agent", sa.Text, nullable=False),
        sa.Column("tool", sa.Text, nullable=False),
        sa.Column("query_spec", JSONB, nullable=False),
        sa.Column("backend", sa.Text, nullable=False),
        sa.Column("snapshot_id", sa.Text, nullable=True),
        sa.Column("digest", sa.Text, nullable=False),
        sa.Column("full_result_ref", sa.Text, nullable=False),
        sa.Column("full_result_sha256", sa.Text, nullable=False),
        sa.Column("redaction_version", sa.Text, nullable=False),
        sa.Column("outcome", sa.Text, nullable=False),
        sa.Column("call_key", sa.Text, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "recorded_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint(r"id ~ '^ev_[0-9a-z]{26}$'", name="evidence_id_format"),
        sa.CheckConstraint("backend IN ('live', 'replay')", name="evidence_backend"),
        sa.CheckConstraint("outcome IN ('ok', 'unavailable', 'error')", name="evidence_outcome"),
        sa.CheckConstraint(
            r"full_result_ref ~ '^cas:sha256:[0-9a-f]{64}$'", name="evidence_full_result_ref"
        ),
        sa.CheckConstraint(r"full_result_sha256 ~ '^[0-9a-f]{64}$'", name="evidence_sha256"),
        sa.CheckConstraint(r"call_key ~ '^[0-9a-f]{64}$'", name="evidence_call_key"),
        sa.CheckConstraint(r"redaction_version ~ '^[1-9][0-9]*$'", name="evidence_redaction"),
        # The reference names the blob whose hash the row records, and the columns that repeat
        # the query agree with it (security review of slice 5).
        sa.CheckConstraint(
            "full_result_ref = 'cas:sha256:' || full_result_sha256", name="evidence_ref_is_hash"
        ),
        sa.CheckConstraint("backend = query_spec ->> 'backend'", name="evidence_backend_matches"),
        sa.CheckConstraint("tool = query_spec -> 'call' ->> 'tool'", name="evidence_tool_matches"),
        sa.CheckConstraint(
            "snapshot_id IS NOT DISTINCT FROM query_spec ->> 'snapshot_id'",
            name="evidence_snapshot_matches",
        ),
    )
    op.create_index(
        "evidence_by_call", "evidence", ["tenant_id", "investigation_id", "call_key", "created_at"]
    )
    # Append-only (SPEC 6.6): rows are never changed or removed, whatever the client.
    op.execute(
        """
        CREATE FUNCTION evidence_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'evidence is append-only: % is not allowed', TG_OP
                USING ERRCODE = 'insufficient_privilege';
        END;
        $$
        """
    )
    op.execute(
        "CREATE TRIGGER evidence_no_update_or_delete BEFORE UPDATE OR DELETE ON evidence"
        " FOR EACH ROW EXECUTE FUNCTION evidence_append_only()"
    )
    op.execute(
        "CREATE TRIGGER evidence_no_truncate BEFORE TRUNCATE ON evidence"
        " FOR EACH STATEMENT EXECUTE FUNCTION evidence_append_only()"
    )
    # ALWAYS: the triggers also fire under `session_replication_role = replica`, which otherwise
    # turns user triggers off for a session without changing the table (security review of
    # slice 5). An owner or superuser can still drop them; the application connects as
    # `faultline_app`, which is neither (deploy/compose/postgres/roles.sql).
    op.execute("ALTER TABLE evidence ENABLE ALWAYS TRIGGER evidence_no_update_or_delete")
    op.execute("ALTER TABLE evidence ENABLE ALWAYS TRIGGER evidence_no_truncate")
    # The server stamps `recorded_at`, and a row cannot claim to be from the future: `find`
    # orders by `recorded_at`, so a client cannot make its row win the dedupe lookup.
    op.execute(
        f"""
        CREATE FUNCTION evidence_stamp() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            NEW.recorded_at := clock_timestamp();
            IF NEW.created_at > clock_timestamp() + interval '{FUTURE_SKEW_SECONDS} seconds' THEN
                RAISE EXCEPTION 'evidence created_at is in the future'
                    USING ERRCODE = 'check_violation';
            END IF;
            RETURN NEW;
        END;
        $$
        """
    )
    op.execute(
        "CREATE TRIGGER evidence_stamp BEFORE INSERT ON evidence"
        " FOR EACH ROW EXECUTE FUNCTION evidence_stamp()"
    )
    op.execute("ALTER TABLE evidence ENABLE ALWAYS TRIGGER evidence_stamp")
    # Least privilege for the application role, when it exists: read and append, nothing else.
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'faultline_app') THEN
                GRANT SELECT, INSERT ON evidence TO faultline_app;
            END IF;
        END;
        $$
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS evidence")
    op.execute("DROP FUNCTION IF EXISTS evidence_append_only()")
    op.execute("DROP FUNCTION IF EXISTS evidence_stamp()")
