"""The Postgres change feed: `ChangeEvent`s in the `change_events` table (SPEC 6.4.1).

The flag watcher and `faultline changes add` write here; the live backend's `list_changes` reads
here. Reads return what `select_changes` returns on the same rows, in the same order: ids sort by
code point (`COLLATE "C"`), as Python sorts them, whatever the database's collation. Rows are only
inserted; the table's triggers refuse any change. Every read filters by tenant.
"""

from typing import Final

from sqlalchemy import insert, or_, select, text
from sqlalchemy.engine import RowMapping
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from faultline.domain.base import TimeWindow
from faultline.domain.errors import ChangeFeedUnavailable, ToolError
from faultline.ledger.repository import DEFAULT_TENANT
from faultline.ledger.schema import change_events as table
from faultline.observability.logging import get_logger
from faultline.telemetry.types import ChangeEvent

MAX_CHANGES: Final = 1000  # per read; a window with more is refused, never silently cut
_log = get_logger(__name__)


class PostgresChangeFeed:
    def __init__(self, engine: AsyncEngine, tenant_id: str = DEFAULT_TENANT) -> None:
        self._engine = engine
        self._tenant = tenant_id

    async def check_writable(self) -> None:
        """Fail now, not at the first change, when the feed cannot be written: Postgres down, wrong
        credentials, or a role without INSERT (security review of the decisions, finding 2). A
        watcher that only checked flagd would look healthy and lose the change that matters."""
        probe = text("SELECT has_table_privilege(current_user, :table, 'INSERT')")
        try:
            async with self._engine.connect() as connection:
                allowed = (await connection.execute(probe, {"table": table.name})).scalar()
        except (SQLAlchemyError, OSError) as error:  # the message can hold SQL: class only
            _log.warning("change_feed_unreachable", error=type(error).__name__)
            raise ChangeFeedUnavailable("the change feed's database cannot be reached") from error
        if allowed is not True:
            raise ChangeFeedUnavailable("the database role may not insert into the change feed")

    async def add(self, changes: list[ChangeEvent]) -> None:
        """Insert the changes in one transaction: all of them or none."""
        if not changes:
            return
        rows = [{**change.model_dump(), "tenant_id": self._tenant} for change in changes]
        try:
            async with self._engine.begin() as connection:
                await connection.execute(insert(table), rows)
        # A refused connection can surface as a bare OSError, not wrapped by SQLAlchemy.
        except (
            SQLAlchemyError,
            OSError,
        ) as error:  # the message can hold SQL and values: class only
            _log.warning("change_feed_write_failed", error=type(error).__name__, count=len(rows))
            raise ChangeFeedUnavailable("the change feed did not store the batch") from error

    async def list(self, window: TimeWindow, *, service: str | None = None) -> list[ChangeEvent]:
        statement = (
            select(table)
            .where(
                table.c.tenant_id == self._tenant,
                table.c.ts_earliest < window.end,
                table.c.ts_latest >= window.start,
            )
            .order_by(table.c.ts_latest, table.c.id.collate("C"))
            .limit(MAX_CHANGES + 1)
        )
        if service is not None:
            statement = statement.where(or_(table.c.service.is_(None), table.c.service == service))
        async with self._engine.connect() as connection:
            rows = (await connection.execute(statement)).mappings().all()
        if len(rows) > MAX_CHANGES:
            raise ToolError(f"more than {MAX_CHANGES} changes in the window; narrow it")
        return [_change(row) for row in rows]


def _change(row: RowMapping) -> ChangeEvent:
    return ChangeEvent.model_validate({name: row[name] for name in ChangeEvent.model_fields})
