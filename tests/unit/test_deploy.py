"""The host's deploy script, against a stand-in for docker, the registry, the running stack and Telegram."""

import http.server
import json
import subprocess
import threading
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest

from infra.host import deploy

OLD, NEW = "sha256:" + "a" * 64, "sha256:" + "b" * 64
TAGS = {OLD: "sha-" + "1" * 40, NEW: "sha-" + "2" * 40}
SECRET = "0rigin-secret-value"
BOT = "123456:bot-token-value"


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class Host:
    """One fake machine: what `prod` points at, which image is up, and what goes wrong."""

    def __init__(self, tmp: Path) -> None:
        self.state = tmp / "state"
        self.etc = tmp / "etc"
        self.state.mkdir()
        self.etc.mkdir()
        (self.etc / "caddy.env").write_text(f"ORIGIN_AUTH_SECRET={SECRET}\n")
        (self.etc / "obs.env").write_text(f"TELEGRAM_BOT_TOKEN={BOT}\nTELEGRAM_CHAT_ID=42\n")
        self.prod = NEW
        self.up: str | None = OLD
        self.broken: set[str] = set()  # images that start and then fail their smoke test
        self.fail: str | None = None  # the docker step that exits non-zero
        self.commands: list[str] = []
        self.alerts: list[str] = []
        self.registry: tuple[int, dict[str, str], bytes] | Exception | None = None
        self.token_status = 200
        self.token_body: bytes = json.dumps({"token": "pull-token"}).encode()
        self.app_tag: str | None = None
        self.trust: tuple[int, bytes] = (200, b"{}")  # what the API route the smoke test asks for answers
        self.record("current", OLD)
        self.record("last_good", OLD)

    def record(self, name: str, digest: str) -> None:
        (self.state / name).write_text(f"APP_IMAGE={deploy.IMAGE}@{digest}\n")

    def recorded(self, name: str) -> str | None:
        path = self.state / name
        return path.read_text().strip().partition("@")[2] if path.exists() else None

    def run(self, argv: Sequence[str], timeout: float) -> tuple[int, str]:
        step = next(s for s in ("pull", "inspect", "migrate", "up") if s in argv)
        self.commands.append(step)
        if step == self.fail:
            raise subprocess.CalledProcessError(1, list(argv), stderr=f"boom {SECRET} {BOT}")
        if step == "inspect":
            tag = self.app_tag if self.app_tag is not None else TAGS[argv[-1].partition("@")[2]]
            return 0, f"PATH=/usr/bin\nAPP_TAG={tag}\n"
        if step == "up":
            env_file = Path(argv[argv.index("--env-file") + 1])
            self.up = env_file.read_text().strip().partition("@")[2]
        return 0, ""

    def http(
        self, method: str, url: str, headers: Mapping[str, str], body: bytes | None = None
    ) -> tuple[int, Mapping[str, str], bytes]:
        if url.startswith("https://api.telegram.org/"):
            assert body is not None
            self.alerts.append(json.loads(body)["text"])
            return 200, {}, b"{}"
        if url.startswith("https://ghcr.io/token"):
            return self.token_status, {}, self.token_body
        if url.startswith("https://ghcr.io/v2/"):
            if isinstance(self.registry, Exception):
                raise self.registry
            return self.registry or (200, {"docker-content-digest": self.prod}, b"")
        assert url.startswith(deploy.ORIGIN), url
        assert headers["X-Origin-Auth"] == SECRET
        if self.up is None or self.up in self.broken:
            raise ConnectionRefusedError(f"refused {SECRET}")
        if url.endswith("/healthz"):
            return 200, {}, json.dumps({"status": "ok", "release": TAGS[self.up]}).encode()
        if url.endswith("/v1/trust"):
            return self.trust[0], {}, self.trust[1]
        return 200, {}, b"{}"

    def main(self) -> int:
        return deploy.main(
            run=self.run, http=self.http, clock=Clock(), state_dir=self.state, env_dir=self.etc
        )


@pytest.fixture
def host(tmp_path: Path) -> Host:
    return Host(tmp_path)


def test_the_same_digest_runs_nothing(host: Host) -> None:
    host.prod = OLD
    assert host.main() == 0
    assert host.commands == [] and host.alerts == []


def test_a_new_digest_that_passes_its_smoke_becomes_the_last_good(host: Host) -> None:
    assert host.main() == 0
    assert host.commands == ["pull", "inspect", "migrate", "up"]
    assert host.up == NEW
    assert host.recorded("current") == host.recorded("last_good") == NEW
    assert host.alerts == []


def test_compose_is_run_as_the_anveshak_project(host: Host) -> None:
    # without -p the project would be named after the directory, and `dev.ps1 down` would not see production
    seen: list[list[str]] = []
    real = host.run

    def run(argv: Sequence[str], timeout: float) -> tuple[int, str]:
        seen.append(list(argv))
        return real(argv, timeout)

    host.run = run  # type: ignore[method-assign]
    host.broken = {NEW}
    assert host.main() == 1
    composed = [argv for argv in seen if argv[1] == "compose"]
    assert len(composed) == 3  # migrate, up, and the rollback's up
    assert all(argv[2:4] == ["-p", "anveshak"] for argv in composed)
    for argv in composed:
        files = [Path(argv[i + 1]) for i, word in enumerate(argv) if word == "-f"]
        assert [file.name for file in files] == ["compose.prod.yml"]
        assert all(file.is_file() for file in files)


def test_a_failed_migration_starts_nothing_and_alerts(host: Host) -> None:
    host.fail = "migrate"
    assert host.main() == 1
    assert "up" not in host.commands
    assert host.recorded("current") == host.recorded("last_good") == OLD
    assert len(host.alerts) == 1 and "migrat" in host.alerts[0]


def test_a_digest_that_failed_is_not_tried_again_every_five_minutes(host: Host) -> None:
    host.fail = "migrate"
    assert host.main() == 1
    host.commands.clear()
    host.alerts.clear()
    assert host.main() == 0
    assert host.commands == [] and host.alerts == []


def test_a_failed_pull_is_tried_again(host: Host) -> None:
    host.fail = "pull"
    assert host.main() == 1
    host.fail = None
    assert host.main() == 0
    assert host.up == NEW


def test_a_failed_smoke_puts_the_last_good_image_back(host: Host) -> None:
    host.broken = {NEW}
    assert host.main() == 1
    assert host.commands == ["pull", "inspect", "migrate", "up", "inspect", "up"]
    assert host.up == OLD
    assert host.recorded("current") == host.recorded("last_good") == OLD
    assert len(host.alerts) == 1
    assert NEW[:19] in host.alerts[0] and OLD[:19] in host.alerts[0] and "down" not in host.alerts[0]


def test_an_image_that_answers_as_another_release_is_rolled_back(host: Host) -> None:
    host.app_tag = "sha-" + "3" * 40
    assert host.main() == 1
    assert host.recorded("last_good") == OLD


def test_a_failed_up_puts_the_last_good_image_back(host: Host) -> None:
    real = host.run

    def run(argv: Sequence[str], timeout: float) -> tuple[int, str]:
        if "up" in argv and host.recorded("current") == NEW:
            host.fail = "up"
        try:
            return real(argv, timeout)
        finally:
            host.fail = None

    host.run = run  # type: ignore[method-assign]
    assert host.main() == 1
    assert host.up == OLD and host.recorded("current") == OLD


def test_when_the_rollback_fails_too_the_alert_says_down(host: Host) -> None:
    host.broken = {NEW, OLD}
    assert host.main() == 1
    assert len(host.alerts) == 1 and "down" in host.alerts[0]
    assert NEW[:19] in host.alerts[0] and OLD[:19] in host.alerts[0]


def test_a_first_deploy_that_fails_has_nothing_to_go_back_to(host: Host) -> None:
    (host.state / "current").unlink()
    (host.state / "last_good").unlink()
    host.broken = {NEW}
    assert host.main() == 1
    assert host.commands.count("up") == 1
    assert len(host.alerts) == 1 and "down" in host.alerts[0]


def test_a_run_that_died_between_up_and_smoke_is_finished_by_the_next(host: Host) -> None:
    host.record("current", NEW)
    assert host.main() == 0
    assert host.commands == ["pull", "inspect", "migrate", "up"]
    assert host.recorded("last_good") == NEW


def test_while_another_run_holds_the_lock_nothing_happens(host: Host) -> None:
    with deploy.locked(host.state / "lock") as mine:
        assert mine
        assert host.main() == 0
    assert host.commands == []


@pytest.mark.parametrize(
    "answer",
    [
        OSError("no route"),
        TimeoutError(),
        (500, {}, b""),
        (401, {"docker-content-digest": NEW}, b""),
        (200, {}, b""),
        (200, {"docker-content-digest": "latest"}, b""),
        (200, {"docker-content-digest": NEW + "\nAPP_IMAGE=evil"}, b""),
        (200, {"docker-content-digest": "sha256:" + "b" * 63}, b""),
    ],
)
def test_a_registry_that_cannot_be_believed_changes_nothing(host: Host, answer: Any) -> None:
    host.registry = answer
    assert host.main() == 1
    assert host.commands == []
    assert host.recorded("current") == host.recorded("last_good") == OLD


@pytest.mark.parametrize("status", [401, 403, 404])
@pytest.mark.parametrize("where", ["token", "manifest"])
def test_a_registry_that_refuses_is_reported_once_and_again_after_it_recovers(
    host: Host, status: int, where: str
) -> None:
    def refuse(refusing: bool) -> None:
        if where == "token":
            host.token_status = status if refusing else 200
        else:
            host.registry = (status, {}, b"") if refusing else None

    refuse(True)
    assert host.main() == host.main() == 1
    assert len(host.alerts) == 1 and str(status) in host.alerts[0]
    assert host.commands == []
    refuse(False)
    host.prod = OLD
    assert host.main() == 0
    refuse(True)
    assert host.main() == 1
    assert len(host.alerts) == 2


def test_a_refusal_alert_that_did_not_go_out_is_tried_again(host: Host) -> None:
    real, sends = host.http, []

    def http(
        method: str, url: str, headers: Mapping[str, str], body: bytes | None = None
    ) -> tuple[int, Mapping[str, str], bytes]:
        if "telegram" in url:
            sends.append(url)
            return 502, {}, b""
        return real(method, url, headers, body)

    host.http = http  # type: ignore[method-assign]
    host.registry = (403, {}, b"")
    host.main()
    host.main()
    assert len(sends) == 2


def test_a_registry_having_a_bad_moment_sends_no_alert(host: Host) -> None:
    host.registry = (503, {}, b"")
    assert host.main() == 1
    assert host.alerts == []


@pytest.mark.parametrize(
    "body", [b"", b"null", b"[]", b"{}", b'{"token": 7}', b"<html>", b'{"token": "a\\nb"}']
)
def test_a_token_answer_that_cannot_be_believed_changes_nothing(host: Host, body: bytes) -> None:
    host.token_body = body
    assert host.main() == 1
    assert host.commands == []


@pytest.mark.parametrize("tag", ["", "dev", "latest", "sha-123"])
def test_an_image_that_does_not_name_its_commit_is_never_started(host: Host, tag: str) -> None:
    host.app_tag = tag
    assert host.main() == 1
    assert "migrate" not in host.commands and "up" not in host.commands
    assert len(host.alerts) == 1


@pytest.mark.parametrize("content", ["", "OTHER=1\n", "ORIGIN_AUTH_SECRET=\n"])
def test_without_the_origin_secret_nothing_starts(host: Host, content: str) -> None:
    (host.etc / "caddy.env").write_text(content)
    assert host.main() == 1
    assert host.commands == []


@pytest.mark.parametrize("fail", [None, "pull", "inspect", "migrate"])
def test_no_secret_reaches_a_log_line_or_an_alert(
    host: Host, capsys: pytest.CaptureFixture[str], fail: str | None
) -> None:
    host.fail = fail
    host.broken = {NEW, OLD}
    assert host.main() == 1
    out = capsys.readouterr()
    said = out.out + out.err + "".join(host.alerts)
    assert said
    for secret in (SECRET, BOT, "pull-token"):
        assert secret not in said


def test_an_alert_that_cannot_be_sent_does_not_stop_the_rollback(host: Host) -> None:
    real = host.http

    def http(
        method: str, url: str, headers: Mapping[str, str], body: bytes | None = None
    ) -> tuple[int, Mapping[str, str], bytes]:
        if "telegram" in url:
            raise OSError(f"cannot reach {url}")
        return real(method, url, headers, body)

    host.http = http  # type: ignore[method-assign]
    host.broken = {NEW}
    assert host.main() == 1
    assert host.up == OLD


def test_a_deploy_during_maintenance_is_not_a_failed_image(host: Host) -> None:
    # every API route answers this while the owner has the switch on, however good the image is
    host.trust = (503, json.dumps({"error": {"code": "maintenance", "message": "back soon"}}).encode())
    assert host.main() == 0
    assert host.recorded("last_good") == NEW and host.recorded("failed") is None
    assert host.alerts == []


@pytest.mark.parametrize(
    "answer",
    [
        (503, json.dumps({"error": {"code": "upstream_unavailable"}}).encode()),
        (503, b""),
        (503, b"<html>"),
        (503, b"[]"),
        (503, json.dumps({"error": None}).encode()),
        (500, json.dumps({"error": {"code": "maintenance"}}).encode()),
    ],
)
def test_any_other_refusal_of_the_api_route_fails_the_smoke(host: Host, answer: tuple[int, bytes]) -> None:
    host.trust = answer
    assert host.main() == 1
    assert host.recorded("failed") == NEW and host.recorded("last_good") == OLD


def test_the_body_of_a_refusal_can_be_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("no_proxy", "127.0.0.1")

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(503)
            self.send_header("Content-Length", "4")
            self.end_headers()
            self.wfile.write(b"busy")

        def log_message(self, *_: Any) -> None:
            pass

    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_address[1]}/v1/trust"
            status, _, body = deploy.http_request("GET", url, {})
        finally:
            server.shutdown()
            thread.join(5)
    assert (status, body) == (503, b"busy")


def test_a_redirect_is_not_followed_so_the_origin_secret_goes_nowhere_else(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    asked: list[str] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            asked.append(self.path)
            self.send_response(302 if self.path == "/healthz" else 200)
            self.send_header("Location", "/elsewhere")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *_: Any) -> None:
            pass

    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_address[1]}/healthz"
            status, _, _ = deploy.http_request("GET", url, {"X-Origin-Auth": SECRET})
        finally:
            server.shutdown()
            thread.join(5)
    assert status == 302
    assert asked == ["/healthz"]


def test_the_units_run_it_every_five_minutes() -> None:
    units = Path(__file__).parents[2] / "infra" / "host" / "systemd"
    service = (units / "anveshak-deploy.service").read_text()
    timer = (units / "anveshak-deploy.timer").read_text()
    assert "Type=oneshot" in service
    assert "ExecStart=/usr/bin/python3 -I /opt/anveshak/infra/host/deploy.py" in service
    assert "OnUnitInactiveSec=5min" in timer
