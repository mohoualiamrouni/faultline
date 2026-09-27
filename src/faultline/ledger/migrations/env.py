"""Alembic environment. Faultline runs migrations only through `faultline.ledger.db`, which
passes an open connection in `config.attributes["connection"]`: this file reads no environment
variable and no URL, so a migration can never reach a database the caller did not open."""

from alembic import context
from sqlalchemy.engine import Connection

from faultline.ledger.schema import metadata

connection = context.config.attributes.get("connection")
if not isinstance(connection, Connection):
    raise RuntimeError("run migrations with `faultline db upgrade`, which passes a connection")
context.configure(connection=connection, target_metadata=metadata, transaction_per_migration=True)
with context.begin_transaction():
    context.run_migrations()
