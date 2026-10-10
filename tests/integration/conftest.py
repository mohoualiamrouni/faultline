"""Integration fixtures: a throwaway Postgres database per test session (`make up` first).

The database URL comes from `FAULTLINE_DATABASE_URL` or the local compose default, never from
`.env`. When Postgres is unreachable the tests are skipped locally and fail in CI
(`FAULTLINE_REQUIRE_DB=1`).
"""

import os
import uuid
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import psycopg
import pytest
from psycopg import sql
from pydantic import SecretStr
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine

from faultline.config.settings import Settings
from faultline.ledger import db
from faultline.ledger.repository import PostgresEvidenceSink
from faultline.ledger.store import FileContentStore

pytestmark = pytest.mark.integration


APP_ROLE = "faultline_app"


def _admin_url() -> str:
    """The owner's URL: it creates the throwaway database and runs the migrations."""
    return Settings(_env_file=None).migration_database_url.get_secret_value()


@pytest.fixture(scope="session")
def database_url() -> Iterator[str]:
    admin = _admin_url()
    name = f"faultline_test_{uuid.uuid4().hex[:12]}"
    try:
        with psycopg.connect(admin, autocommit=True, connect_timeout=3) as connection:
            connection.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
            # The application role, before the migration that grants it rights. `make up`
            # creates it with a password; a bare CI database gets a role that cannot log in.
            exists = connection.execute(
                "SELECT 1 FROM pg_roles WHERE rolname = %s", (APP_ROLE,)
            ).fetchone()
            if exists is None:
                connection.execute(
                    sql.SQL("CREATE ROLE {} NOLOGIN").format(sql.Identifier(APP_ROLE))
                )
    except psycopg.OperationalError as error:
        if os.environ.get("FAULTLINE_REQUIRE_DB") == "1":
            raise
        pytest.skip(f"Postgres is not reachable ({type(error).__name__}); run `make up`")
    try:
        # Rebuilt with the database replaced, so query parameters (sslmode) are kept.
        yield make_url(admin).set(database=name).render_as_string(hide_password=False)
    finally:
        with psycopg.connect(admin, autocommit=True, connect_timeout=3) as connection:
            connection.execute(
                sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name))
            )


@pytest.fixture
async def engine(database_url: str) -> AsyncIterator[AsyncEngine]:
    settings = Settings(
        _env_file=None,
        database_url=SecretStr(database_url),
        migration_database_url=SecretStr(database_url),
    )
    created = db.create_engine(settings, migrations=True)
    await db.upgrade(created)
    try:
        yield created
    finally:
        await db.downgrade(created)
        await created.dispose()


@pytest.fixture
def sink(engine: AsyncEngine, tmp_path: Path) -> PostgresEvidenceSink:
    return PostgresEvidenceSink(engine, FileContentStore(tmp_path / "evidence"))


@pytest.fixture(autouse=True)
def cli_leaves_logging_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    """As in the unit tests: the CLI's process-wide logging setup is off in tests."""
    monkeypatch.setattr("faultline.cli.configure_logging", lambda **_: None)
