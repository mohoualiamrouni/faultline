"""Change feed table, append-only (SPEC 6.4.1, M1 plan condition 3).

Each change carries a time interval, `ts_earliest <= ts_latest <= observed_at`, the same rule
`ChangeEvent` enforces, checked again here so a row written by another client cannot break it.

Revision ID: 0002
Revises: 0001
Create Date: 2026-09-29
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

MAX_TEXT = 2000


def upgrade() -> None:
    op.create_table(
        "change_events",
        sa.Column("id", sa.Text, primary_key=True),
        sa.Column("tenant_id", sa.Text, nullable=False, server_default="local"),
        sa.Column("kind", sa.Text, nullable=False),
        sa.Column("target", sa.Text, nullable=False),
        sa.Column("service", sa.Text, nullable=True),
        sa.Column("description", sa.Text, nullable=False),
        sa.Column("author", sa.Text, nullable=True),
        sa.Column("ts_earliest", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ts_latest", sa.DateTime(timezone=True), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "recorded_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint(r"id ~ '^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$'", name="change_id_format"),
        sa.CheckConstraint("kind IN ('flag', 'deploy', 'config')", name="change_kind"),
        sa.CheckConstraint(
            "ts_earliest <= ts_latest AND ts_latest <= observed_at", name="change_interval"
        ),
        sa.CheckConstraint(
            f"length(target) BETWEEN 1 AND {MAX_TEXT}"
            f" AND (service IS NULL OR length(service) BETWEEN 1 AND {MAX_TEXT})"
            f" AND length(description) <= {MAX_TEXT}"
            f" AND (author IS NULL OR length(author) <= {MAX_TEXT})",
            name="change_text_lengths",
        ),
    )
    op.create_index("change_events_by_time", "change_events", ["tenant_id", "ts_latest", "id"])
    # Append-only, like the evidence table: a change that happened cannot be edited away.
    op.execute(
        """
        CREATE FUNCTION change_events_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'change_events is append-only: % is not allowed', TG_OP
                USING ERRCODE = 'insufficient_privilege';
        END;
        $$
        """
    )
    op.execute(
        "CREATE TRIGGER change_events_no_update_or_delete BEFORE UPDATE OR DELETE ON change_events"
        " FOR EACH ROW EXECUTE FUNCTION change_events_append_only()"
    )
    op.execute(
        "CREATE TRIGGER change_events_no_truncate BEFORE TRUNCATE ON change_events"
        " FOR EACH STATEMENT EXECUTE FUNCTION change_events_append_only()"
    )
    op.execute("ALTER TABLE change_events ENABLE ALWAYS TRIGGER change_events_no_update_or_delete")
    op.execute("ALTER TABLE change_events ENABLE ALWAYS TRIGGER change_events_no_truncate")
    # The server stamps `recorded_at`; `observed_at` is the writer's clock and stays as written.
    op.execute(
        """
        CREATE FUNCTION change_events_stamp() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            NEW.recorded_at := clock_timestamp();
            RETURN NEW;
        END;
        $$
        """
    )
    op.execute(
        "CREATE TRIGGER change_events_stamp BEFORE INSERT ON change_events"
        " FOR EACH ROW EXECUTE FUNCTION change_events_stamp()"
    )
    op.execute("ALTER TABLE change_events ENABLE ALWAYS TRIGGER change_events_stamp")
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'faultline_app') THEN
                GRANT SELECT, INSERT ON change_events TO faultline_app;
            END IF;
        END;
        $$
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS change_events")
    op.execute("DROP FUNCTION IF EXISTS change_events_append_only()")
    op.execute("DROP FUNCTION IF EXISTS change_events_stamp()")
