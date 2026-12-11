from sqlalchemy import URL, text
from sqlalchemy.ext.asyncio import create_async_engine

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

    async def ping(self) -> None:
        async with self.engine.connect() as connection:
            await connection.execute(text("SELECT 1"))

    async def close(self) -> None:
        await self.engine.dispose()
