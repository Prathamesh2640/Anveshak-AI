from contextlib import asynccontextmanager

import httpx
import pytest

from anveshak.api.app import create_app
from anveshak.core.common.config import Settings


@pytest.fixture
def settings():
    """Settings that need no .env: enough for everything that does not touch a real service."""
    return Settings(_env_file=None, anv_app_password="unit-test-only")


@asynccontextmanager
async def client_for(app):
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="https://test") as client:
            yield client


@pytest.fixture
async def app(settings):
    return create_app(settings)


@pytest.fixture
async def client(app):
    async with client_for(app) as c:
        yield c
