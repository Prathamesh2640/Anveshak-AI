from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import UUID

from sqlalchemy import URL, text
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine

from anveshak.core.common.config import Settings


class Database:
    """Connections as the least-privileged application role."""

    def __init__(self, settings: Settings) -> None:
        url = URL.create(
            "postgresql+asyncpg",
            username="anv_app",
            password=settings.anv_app_password.get_secret_value(),
            host=settings.db_host,
            port=settings.db_port,
            database=settings.db_name,
        )
        self.engine = create_async_engine(
            url,
            pool_pre_ping=True,
            pool_timeout=5,
            hide_parameters=True,  # keep query values out of exception messages
            connect_args={"timeout": 5, "command_timeout": 15},
        )

    @asynccontextmanager
    async def tx(self) -> AsyncIterator[AsyncConnection]:
        """A transaction with no principal: row-level security hides every owned row."""
        async with self.engine.begin() as connection:
            yield connection

    @asynccontextmanager
    async def principal_tx(self, pid: UUID) -> AsyncIterator[AsyncConnection]:
        async with self.tx() as connection:
            # local to the transaction, so a pooled connection never carries it to the next request
            await connection.execute(
                text("SELECT set_config('app.principal', :pid, true)"), {"pid": str(pid)}
            )
            yield connection

    async def ping(self) -> None:
        async with self.engine.connect() as connection:
            await connection.execute(text("SELECT 1"))

    async def close(self) -> None:
        await self.engine.dispose()
