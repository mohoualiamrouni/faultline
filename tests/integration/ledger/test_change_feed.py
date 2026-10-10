"""The change_events table: migration, append-only, interval check, parity with `select_changes`,
and `faultline changes add` / `list` against a real database."""

import asyncio
import json
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine
from typer.testing import CliRunner

from faultline.cli import app
from faultline.domain.base import TimeWindow
from faultline.domain.errors import ChangeFeedUnavailable, ToolError
from faultline.ledger.changes import MAX_CHANGES, PostgresChangeFeed
from faultline.ledger.schema import change_events as table
from faultline.telemetry.types import ChangeEvent, select_changes

pytestmark = pytest.mark.integration

T = datetime(2026, 9, 29, 11, 0, tzinfo=UTC)


def change(
    id_: str, earliest: timedelta, latest: timedelta, service: str | None = None
) -> ChangeEvent:
    return ChangeEvent(
        id=id_, kind="flag", target="paymentFailure", service=service, description="off -> 50%",
        author=None, ts_earliest=T + earliest, ts_latest=T + latest, observed_at=T + latest,
    )  # fmt: skip


# Ids that a linguistic collation orders differently from code points ("B" < "a", "-" < "_").
CHANGES = [
    change("a-2", timedelta(0), timedelta(0)),
    change("a_1", timedelta(0), timedelta(0), "cart"),
    change("B", timedelta(0), timedelta(0), "checkout"),
    change("A", timedelta(0), timedelta(0)),
    change("wide", timedelta(minutes=-5), timedelta(minutes=2)),
    change("late", timedelta(minutes=9), timedelta(minutes=12), "checkout"),
    change("old", timedelta(minutes=-30), timedelta(minutes=-20)),
]


@pytest.fixture
def feed(engine: AsyncEngine) -> PostgresChangeFeed:
    return PostgresChangeFeed(engine)


async def test_migration_creates_the_table_the_code_expects(engine: AsyncEngine) -> None:
    async with engine.connect() as connection:
        columns = await connection.run_sync(
            lambda sync: {c["name"] for c in inspect(sync).get_columns("change_events")}
        )
    assert columns == {column.name for column in table.columns}


@pytest.mark.parametrize(
    ("start", "end", "service"),
    [
        (timedelta(minutes=-60), timedelta(minutes=60), None),
        (timedelta(0), timedelta(minutes=10), None),
        (timedelta(0), timedelta(minutes=10), "checkout"),
        (timedelta(minutes=1), timedelta(minutes=9), None),
        (timedelta(minutes=-20), timedelta(minutes=-20), None),
    ],
)
async def test_reads_equal_select_changes(
    feed: PostgresChangeFeed, start: timedelta, end: timedelta, service: str | None
) -> None:
    await feed.add(CHANGES)
    window = TimeWindow(start=T + start, end=T + end)
    assert await feed.list(window, service=service) == select_changes(CHANGES, window, service)


async def test_times_come_back_in_utc(feed: PostgresChangeFeed, engine: AsyncEngine) -> None:
    await feed.add(CHANGES[:1])
    async with engine.begin() as connection:
        await connection.execute(text("SET TIME ZONE 'Europe/Paris'"))
    [read] = await feed.list(TimeWindow(start=T, end=T + timedelta(minutes=1)))
    assert read.ts_latest == T
    assert read.ts_latest.utcoffset() == timedelta(0)


@pytest.mark.parametrize(
    "statement",
    ["UPDATE change_events SET description = 'x'", "DELETE FROM change_events",
     "TRUNCATE change_events"],
)  # fmt: skip
async def test_the_table_is_append_only(
    feed: PostgresChangeFeed, engine: AsyncEngine, statement: str
) -> None:
    await feed.add(CHANGES[:1])
    with pytest.raises(DBAPIError, match="append-only"):
        async with engine.begin() as connection:
            await connection.execute(text(statement))


async def test_the_database_refuses_a_reversed_interval(engine: AsyncEngine) -> None:
    with pytest.raises(IntegrityError, match="change_interval"):
        async with engine.begin() as connection:
            await connection.execute(text(
                "INSERT INTO change_events (id, kind, target, description, ts_earliest,"
                " ts_latest, observed_at) VALUES ('c1', 'flag', 'f', '', now(),"
                " now() - interval '1 minute', now())"))  # fmt: skip


async def test_a_batch_is_all_or_nothing(feed: PostgresChangeFeed) -> None:
    with pytest.raises(ChangeFeedUnavailable) as raised:
        await feed.add([CHANGES[0], CHANGES[0]])  # duplicate id
    assert isinstance(raised.value.__cause__, IntegrityError)
    assert (
        await feed.list(TimeWindow(start=T - timedelta(hours=1), end=T + timedelta(hours=1))) == []
    )


async def test_other_tenants_are_invisible(engine: AsyncEngine) -> None:
    await PostgresChangeFeed(engine, tenant_id="other").add(CHANGES)
    window = TimeWindow(start=T - timedelta(hours=1), end=T + timedelta(hours=1))
    assert await PostgresChangeFeed(engine).list(window) == []


async def test_a_window_with_too_many_changes_is_refused(feed: PostgresChangeFeed) -> None:
    await feed.add([change(f"c{n}", timedelta(0), timedelta(0)) for n in range(MAX_CHANGES + 1)])
    with pytest.raises(ToolError, match="narrow"):
        await feed.list(TimeWindow(start=T, end=T + timedelta(seconds=1)))


async def test_cli_add_then_list(
    engine: AsyncEngine, database_url: str, monkeypatch: pytest.MonkeyPatch, tmp_path: object
) -> None:
    monkeypatch.chdir(str(tmp_path))  # no .env here
    monkeypatch.setenv("FAULTLINE_DATABASE_URL", database_url)
    runner = CliRunner()
    # The CLI runs its own event loop (`asyncio.run`), so it runs outside the test's loop.
    added = await asyncio.to_thread(runner.invoke, app, [
        "changes", "add", "--kind", "deploy", "--target", "checkout", "--service", "checkout",
        "--description", "v2.1", "--at", "2026-09-28T13:00:00+02:00"])  # fmt: skip
    assert added.exit_code == 0, added.output
    listed = await asyncio.to_thread(runner.invoke, app, [
        "changes", "list", "--start", "2026-09-28T10:00:00Z", "--end", "2026-09-28T12:00:00Z",
        "--service", "checkout"])  # fmt: skip
    assert listed.exit_code == 0, listed.output
    [row] = [json.loads(line) for line in listed.output.splitlines()]
    assert row["ts_earliest"] == row["ts_latest"] == "2026-09-28T11:00:00Z"
    assert row["kind"] == "deploy"
