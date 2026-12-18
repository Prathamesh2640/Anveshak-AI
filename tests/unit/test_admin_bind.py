"""The admin listener starts only on this machine, the tailnet or the admin network, and with a strong token."""

import pytest
from pydantic import ValidationError

from anveshak.admin.app import AdminSettings, allowed_bind

GOOD = {"anv_maint_password": "x", "admin_token": "t" * 32}


def make(**changes):
    return AdminSettings(_env_file=None, **(GOOD | changes))


@pytest.mark.parametrize(
    "host", ["127.0.0.1", "127.9.9.9", "::1", "100.64.0.1", "100.127.255.254", "172.31.1.10"]
)
def test_loopback_the_tailnet_and_the_admin_network_are_allowed(host):
    assert allowed_bind(host)
    assert make(admin_bind=host).admin_bind == host


@pytest.mark.parametrize(
    "host",
    [
        "0.0.0.0",
        "::",
        "192.168.1.5",
        "10.0.0.1",
        "100.63.255.255",
        "100.128.0.1",
        "172.31.0.5",  # the network the other containers are on
        "172.31.2.10",
        "localhost",
        "",
        "::ffff:8.8.8.8",
    ],
)
def test_anything_else_stops_the_process(host):
    assert not allowed_bind(host)
    with pytest.raises(ValidationError):
        make(admin_bind=host)


def test_a_token_under_32_bytes_stops_the_process():
    assert make(admin_token="t" * 32)
    with pytest.raises(ValidationError) as refused:
        make(admin_token="t" * 31)
    assert "ttttt" not in str(refused.value)  # the token is not repeated back


@pytest.mark.parametrize(
    "token", ["é" * 20, "t" * 31 + " ", "t" * 31 + "\n", "t" * 31 + "\x00", "t" * 31 + "\x7f"]
)
def test_a_token_is_printable_ascii_without_spaces(token):
    with pytest.raises(ValidationError) as refused:
        make(admin_token=token)
    assert "ttttt" not in str(refused.value)
