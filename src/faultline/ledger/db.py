"""Database access for the ledger: the engine and migrations.

The URL comes from `Settings.database_url` (a secret: never logged, never in an error message).
Every connection has a connect timeout and a statement timeout (CLAUDE.md: timeouts on every
network call). Migrations run through Alembic on a connection this module opens, from the
migration scripts inside the package.
"""

from importlib import resources
from typing import Final

from alembic import command
from alembic.config import Config
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from faultline.config.settings import Settings
from faultline.domain.errors import ConfigError

CONNECT_TIMEOUT_SECONDS: Final = 5
STATEMENT_TIMEOUT_MS: Final = 10_000
# Migrations may rewrite or index a large table: a longer statement timeout, and a lock timeout so
# a migration waiting on a busy table gives up instead of queueing every writer behind it.
MIGRATION_STATEMENT_TIMEOUT_MS: Final = 600_000
MIGRATION_LOCK_TIMEOUT_MS: Final = 5_000


def async_url(database_url: str) -> str:
    """`postgresql://...` as SQLAlchemy's psycopg 3 async URL. Pure."""
    for prefix in ("postgresql+psycopg://", "postgresql://", "postgres://"):
        if database_url.startswith(prefix):
            return "postgresql+psycopg://" + database_url[len(prefix) :]
    raise ConfigError("FAULTLINE_DATABASE_URL must be a postgresql:// URL")


def create_engine(settings: Settings, *, migrations: bool = False) -> AsyncEngine:
    """The application engine (role `faultline_app`), or with `migrations` the owner's engine."""
    url = settings.migration_database_url if migrations else settings.database_url
    options = (
        f"-c statement_timeout={MIGRATION_STATEMENT_TIMEOUT_MS}"
        f" -c lock_timeout={MIGRATION_LOCK_TIMEOUT_MS}"
        if migrations
        else f"-c statement_timeout={STATEMENT_TIMEOUT_MS}"
    )
    return create_async_engine(
        async_url(url.get_secret_value()),
        pool_pre_ping=True,
        hide_parameters=True,  # bound values (digests, specs) never appear in error messages
        connect_args={
            "connect_timeout": CONNECT_TIMEOUT_SECONDS,
            "options": f"{options} -c timezone=UTC",
        },
    )


def _alembic_config(connection: Connection) -> Config:
    config = Config()
    config.set_main_option(
        "script_location", str(resources.files("faultline.ledger") / "migrations")
    )
    config.attributes["connection"] = connection
    return config


async def upgrade(engine: AsyncEngine, revision: str = "head") -> None:
    async with engine.begin() as connection:
        await connection.run_sync(lambda sync: command.upgrade(_alembic_config(sync), revision))


async def downgrade(engine: AsyncEngine, revision: str = "base") -> None:
    async with engine.begin() as connection:
        await connection.run_sync(lambda sync: command.downgrade(_alembic_config(sync), revision))
