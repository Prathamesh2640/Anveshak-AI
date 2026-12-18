import asyncio.proactor_events
import asyncio.selector_events
import base64
import socket
import threading
from contextlib import asynccontextmanager

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from anveshak.api.app import create_app
from anveshak.core.common.config import Settings

LOOPBACK = {"localhost", "127.0.0.1", "::1"}


class NetworkBlocked(RuntimeError):
    """A test tried to reach something other than this machine."""


def _check(host: object) -> None:
    name = host.decode() if isinstance(host, bytes) else host
    if name is not None and name not in LOOPBACK:
        raise NetworkBlocked(f"tests must not use the network: {name}")


def _guarded(real):
    def connect(sock, address):
        if sock.family in (socket.AF_INET, socket.AF_INET6):
            _check(address[0])
        return real(sock, address)

    return connect


def _guarded_async(real):
    async def sock_connect(loop, sock, address):
        if sock.family in (socket.AF_INET, socket.AF_INET6):  # a Unix socket's address is a path
            _check(address[0])
        return await real(loop, sock, address)

    return sock_connect


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """No test spends quota or depends on a provider: every route off this machine is closed."""
    getaddrinfo = socket.getaddrinfo

    def guarded_getaddrinfo(host, *args, **kwargs):
        _check(host)
        return getaddrinfo(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", guarded_getaddrinfo)

    for method in ("connect", "connect_ex"):
        monkeypatch.setattr(socket.socket, method, _guarded(getattr(socket.socket, method)))
    # asyncio connects without going through socket.connect, on Windows and on Linux
    for loop in (
        asyncio.proactor_events.BaseProactorEventLoop,
        asyncio.selector_events.BaseSelectorEventLoop,
    ):
        monkeypatch.setattr(loop, "sock_connect", _guarded_async(loop.sock_connect))


@pytest.fixture(autouse=True)
def no_local_models(monkeypatch):
    """Loading the real models takes seconds; only their own tests do."""
    monkeypatch.setenv("MODEL_DIR", "no-models-in-tests")


@pytest.fixture(scope="session")
def dead_port():
    """A service that is down: it hangs up at once. Windows takes seconds to give up on a closed port."""
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen()

    def hang_up():
        while True:
            try:
                connection, _ = server.accept()
            except OSError:
                return
            connection.close()

    threading.Thread(target=hang_up, daemon=True).start()
    yield server.getsockname()[1]
    server.close()


@pytest.fixture
def settings():
    """Settings that need no .env: enough for everything that does not touch a real service."""
    pem = Ed25519PrivateKey.generate().private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    return Settings(
        _env_file=None,
        env="dev",
        anv_app_password="unit-test-only",
        jwt_private_key_b64=base64.b64encode(pem).decode(),
        jwt_kid="test",
        ip_hash_secret="unit-test-only-address-hash-secret",
        canary_token_seed="unit-test-only-canary-token-seed!",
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
