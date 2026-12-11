import base64
from contextlib import asynccontextmanager

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from anveshak.api.app import create_app
from anveshak.core.common.config import Settings


@pytest.fixture
def settings():
    """Settings that need no .env: enough for everything that does not touch a real service."""
    pem = Ed25519PrivateKey.generate().private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    return Settings(
        _env_file=None,
        anv_app_password="unit-test-only",
        jwt_private_key_b64=base64.b64encode(pem).decode(),
        jwt_kid="test",
    )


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
