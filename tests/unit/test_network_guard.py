import socket

import httpx
import pytest

from ..conftest import NetworkBlocked


def test_a_name_outside_this_machine_cannot_be_looked_up():
    with pytest.raises(NetworkBlocked):
        socket.getaddrinfo("example.com", 443)


def test_a_blocking_socket_cannot_leave_this_machine():
    with socket.socket() as sock, pytest.raises(NetworkBlocked):
        sock.connect(("1.1.1.1", 443))


async def test_an_async_client_cannot_leave_this_machine():
    async with httpx.AsyncClient(timeout=2) as client:
        # the connection runs in a task group, which wraps what is raised inside it
        with pytest.RaisesGroup(NetworkBlocked, allow_unwrapped=True, flatten_subgroups=True):
            await client.get("http://1.1.1.1/")


async def test_loopback_still_works():
    with socket.create_server(("127.0.0.1", 0)) as server, socket.socket() as sock:
        sock.connect(server.getsockname())
