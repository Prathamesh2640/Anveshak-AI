"""Migrations run as anv_owner. The application process never receives that password."""

import asyncio

from alembic import context
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL, Connection
from sqlalchemy.ext.asyncio import create_async_engine


class OwnerSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)

    db_host: str = "127.0.0.1"
    db_port: int = 5432
    db_name: str = "anveshak"
    anv_owner_password: SecretStr


def _run(connection: Connection) -> None:
    # After a rollback an older image meets a newer database. Migrations only add, so it runs on it as it is;
    # without this check `upgrade head` fails on the revision it has never heard of and the rollback with it.
    at = set(MigrationContext.configure(connection).get_current_heads())
    connection.rollback()  # the read opened a transaction, and the migration opens its own
    if unknown := at - {r.revision for r in ScriptDirectory.from_config(context.config).walk_revisions()}:
        print(f"the database is newer than this image ({', '.join(sorted(unknown))}); nothing to migrate")
        return
    context.configure(connection=connection)
    with context.begin_transaction():
        context.run_migrations()


async def _main() -> None:
    settings = OwnerSettings()
    engine = create_async_engine(
        URL.create(
            "postgresql+asyncpg",
            username="anv_owner",
            password=settings.anv_owner_password.get_secret_value(),
            host=settings.db_host,
            port=settings.db_port,
            database=settings.db_name,
        ),
        hide_parameters=True,
        connect_args={"timeout": 5},
    )
    async with engine.connect() as connection:
        await connection.run_sync(_run)
    await engine.dispose()


asyncio.run(_main())
