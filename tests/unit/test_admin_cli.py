"""`anv-admin` builds the right request for each command, and keeps the token out of everything it prints."""

import json
from uuid import uuid4

import httpx
import pytest

from anveshak.admin.cli import main

TOKEN = "t0ken-" + "x" * 40
SESSION = f"p:{uuid4()}"
ADDRESS = "ip:" + "ab" * 16


class Server:
    """A stand-in for the listener that records what it was sent."""

    def __init__(self, status: int = 200, body: object = None) -> None:
        self.status, self.body = status, {"ok": True} if body is None else body
        self.seen: list[httpx.Request] = []

    def transport(self) -> httpx.MockTransport:
        def answer(request: httpx.Request) -> httpx.Response:
            self.seen.append(request)
            return httpx.Response(self.status, json=self.body)

        return httpx.MockTransport(answer)


@pytest.fixture(autouse=True)
def environment(monkeypatch):
    monkeypatch.setenv("ADMIN_TOKEN", TOKEN)
    monkeypatch.delenv("ADMIN_URL", raising=False)


def run(argv: list[str], server: Server) -> int:
    return main(argv, transport=server.transport(), env_file=None)


@pytest.mark.parametrize(
    "argv, method, path, body",
    [
        (["flags", "get"], "GET", "/admin/flags", None),
        (["flags", "set", "maintenance", "true"], "PUT", "/admin/flags/maintenance", {"value": True}),
        (["flags", "set", "read_only", "false"], "PUT", "/admin/flags/read_only", {"value": False}),
        (
            ["ban", SESSION, "--hours", "3", "--reason", "spam"],
            "POST",
            "/admin/bans",
            {"subject": SESSION, "hours": 3, "reason": "spam"},
        ),
        (["ban", ADDRESS], "POST", "/admin/bans", {"subject": ADDRESS, "hours": 1, "reason": ""}),
        (["unban", SESSION], "DELETE", f"/admin/bans/{SESSION}", None),
        (["events"], "GET", "/admin/events", None),
        (
            ["tombstone", "https://x.example/a?b=1", "--reason", "asked"],
            "POST",
            "/admin/tombstones",
            {"url": "https://x.example/a?b=1", "reason": "asked"},
        ),
        (["purge"], "POST", "/admin/purge", None),
    ],
)
def test_each_command_sends_the_right_request_with_the_token(argv, method, path, body, capsys):
    server = Server()

    assert run(argv, server) == 0

    (sent,) = server.seen
    assert (sent.method, sent.url.path) == (method, path)
    assert sent.headers["x-admin-token"] == TOKEN
    assert (json.loads(sent.content) if sent.content else None) == body
    assert json.loads(capsys.readouterr().out) == {"ok": True}


def test_events_ask_for_the_hours_given_and_24_otherwise():
    server = Server()

    run(["events"], server)
    run(["events", "--hours", "72"], server)

    assert [r.url.params["hours"] for r in server.seen] == ["24", "72"]


def test_a_refused_action_exits_1_and_never_prints_the_token(capsys):
    body = {"error": {"code": "forbidden", "message": f"Not allowed {TOKEN}.", "trace_id": "t"}}

    assert run(["flags", "get"], Server(403, body)) == 1

    shown = capsys.readouterr()
    assert TOKEN not in shown.out + shown.err
    assert "forbidden" in shown.err


def test_a_server_that_does_not_answer_exits_1(capsys):
    def down(request):
        raise httpx.ConnectError("refused", request=request)

    assert main(["purge"], transport=httpx.MockTransport(down), env_file=None) == 1
    assert "reach" in capsys.readouterr().err


def test_with_no_token_nothing_is_sent_and_it_exits_2(monkeypatch, capsys):
    monkeypatch.delenv("ADMIN_TOKEN")
    server = Server()

    assert run(["flags", "get"], server) == 2
    assert server.seen == []
    assert "ADMIN_TOKEN" in capsys.readouterr().err


@pytest.mark.parametrize(
    "argv",
    [
        ["flags", "set", "cache_generation", "true"],
        ["flags", "set", "maintenance", "maybe"],
        ["ban", "p:not-a-uuid"],
        ["ban", SESSION, "--hours", "x"],
        ["unban", "../../x"],
        ["unban", SESSION + "/.."],
        ["events", "--hours", "x"],
        ["tombstone"],
        ["nonsense"],
        [],
    ],
)
def test_bad_arguments_exit_2_and_send_nothing(argv):
    server = Server()

    with pytest.raises(SystemExit) as stopped:
        run(argv, server)

    assert stopped.value.code == 2
    assert server.seen == []


def test_the_address_comes_from_admin_url(monkeypatch):
    monkeypatch.setenv("ADMIN_URL", "http://100.64.0.9:8081")
    server = Server()

    run(["flags", "get"], server)

    assert str(server.seen[0].url) == "http://100.64.0.9:8081/admin/flags"


def test_it_does_not_follow_a_redirect_with_the_token(capsys):
    def elsewhere(request):
        return httpx.Response(307, headers={"location": "http://evil.example/"})

    assert main(["flags", "get"], transport=httpx.MockTransport(elsewhere), env_file=None) == 1
