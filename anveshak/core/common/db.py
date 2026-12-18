from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Protocol
from uuid import UUID

from pydantic import SecretStr
from sqlalchemy import URL, text
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine


class DbPlace(Protocol):
    db_host: str
    db_port: int
    db_name: str


class Database:
    """Connections as the least-privileged application role, unless the maintenance process names its own."""

    def __init__(
        self, settings: DbPlace, *, role: str = "anv_app", password: SecretStr | None = None
    ) -> None:
        if password is None:
            password = getattr(settings, "anv_app_password")  # noqa: B009 - the api's and the worker's settings have it
        assert password is not None
        url = URL.create(
            "postgresql+asyncpg",
            username=role,
            password=password.get_secret_value(),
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
