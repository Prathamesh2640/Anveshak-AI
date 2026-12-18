"""The drill stack listens on this machine only, runs pinned images and holds no secret of its own, and the
traffic script spends nothing that was not agreed to."""

import json
import re
from pathlib import Path

import httpx
import pytest
import yaml

from scripts import traffic

ROOT = Path(__file__).parents[2]
INFRA = ROOT / "infra"
STACK = yaml.safe_load((INFRA / "compose.obs.yml").read_text(encoding="utf-8"))
SERVICES = STACK["services"]
_SECRET = re.compile(r"PASSWORD|SECRET|TOKEN|SEED|KEY$|_KEY_B64|DATA_SOURCE_NAME")


def test_every_published_port_is_on_this_machine_only():
    published = [port for service in SERVICES.values() for port in service.get("ports", [])]

    assert sorted(published) == ["127.0.0.1:3000:3000", "127.0.0.1:8001:8000", "127.0.0.1:9090:9090"]
    assert not any("network_mode" in service for service in SERVICES.values())


def test_every_image_is_pinned_by_digest_or_built_from_our_dockerfile():
    for name, service in SERVICES.items():
        if "build" in service:
            assert service["build"] == {"context": "..", "dockerfile": "infra/docker/Dockerfile"}, name
        else:
            assert re.fullmatch(r"\S+@sha256:[0-9a-f]{64}", service["image"]), name


def test_no_secret_is_written_in_the_file_and_each_service_has_a_memory_limit():
    for name, service in SERVICES.items():
        assert "mem_limit" in service, name
        assert "env_file" not in service, name  # each is given only what it names
        for key, value in service.get("environment", {}).items():
            if not _SECRET.search(key):
                continue
            if key == "DATA_SOURCE_NAME":
                assert re.search(r"://anv_monitor:\$\{ANV_MONITOR_PASSWORD:\?[^}]*\}@", value), name
            else:
                assert re.fullmatch(r"\$\{[A-Z0-9_]+(:\?[^}]*|:-)?\}", str(value)), f"{name}: {key}"


def test_the_app_containers_hold_no_maintenance_or_admin_secret_and_the_worker_none_of_the_apis():
    api, worker = SERVICES["api"]["environment"], SERVICES["worker"]["environment"]
    never = {"PG_SUPERUSER_PASSWORD", "ANV_OWNER_PASSWORD", "ANV_MAINT_PASSWORD", "ADMIN_TOKEN"}

    assert not never & (api.keys() | worker.keys())
    assert not {"JWT_PRIVATE_KEY_B64", "IP_HASH_SECRET", "TURNSTILE_SECRET"} & worker.keys()
    assert api["ENV"] == worker["ENV"] == "dev"


def test_grafana_takes_no_sign_up_and_no_anonymous_visitor():
    environment = SERVICES["grafana"]["environment"]

    assert environment["GF_USERS_ALLOW_SIGN_UP"] == "false"
    assert environment["GF_AUTH_ANONYMOUS_ENABLED"] == "false"
    assert environment["GF_SECURITY_ADMIN_PASSWORD"].startswith("${GRAFANA_ADMIN_PASSWORD:?")


def test_every_target_prometheus_asks_is_a_service_here():
    scraped = (INFRA / "prometheus" / "prometheus.yml").read_text(encoding="utf-8")
    hosts = set(re.findall(r'"(?:redis://)?([a-z-]+):\d+"', scraped)) | {"api"}
    used_with = yaml.safe_load((INFRA / "compose.dev.yml").read_text(encoding="utf-8"))["services"]

    assert hosts <= SERVICES.keys() | used_with.keys()


def test_obs_down_removes_every_service_of_the_drill_and_no_other():
    script = (ROOT / "scripts" / "dev.ps1").read_text(encoding="utf-8")
    (removed,) = re.findall(r"rm --stop --force ([a-z -]+?) \}", script)

    assert sorted(removed.split()) == sorted(SERVICES)


def client(answers: list[httpx.Response], sent: list[httpx.Request]) -> httpx.Client:
    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return answers.pop(0)

    return httpx.Client(transport=httpx.MockTransport(answer), base_url=traffic.URL)


@pytest.mark.parametrize("said", ["", "y", "no"])
def test_without_yes_nothing_is_sent(said):
    sent: list[httpx.Request] = []

    assert traffic.send(3, client([], sent), ask=lambda _: said) == 1
    assert sent == []


def test_with_yes_one_session_searches_waiting_out_the_minute_but_not_the_day():
    sent: list[httpx.Request] = []
    waited: list[float] = []
    answers = [
        httpx.Response(200, json={"token": "t"}),
        httpx.Response(429, headers={"Retry-After": "15"}),
        httpx.Response(200, json={"state": "FOUND"}),
        httpx.Response(429, headers={"Retry-After": "3600"}),
    ]

    done = traffic.send(3, client(answers, sent), ask=lambda _: "yes", sleep=waited.append)

    assert done == 1 and waited == [15]
    assert [request.url.path for request in sent] == ["/v1/sessions"] + ["/v1/search"] * 3
    first, again, second = sent[1:]
    assert first.content == again.content != second.content
    assert json.loads(first.content) == {"text": traffic.queries(1)[0], "stream": False}
    assert {request.headers["x-session-token"] for request in sent[1:]} == {"t"}


def test_the_worker_turns_off_the_images_health_check_of_a_port_it_does_not_serve():
    assert SERVICES["worker"]["healthcheck"] == {"disable": True}
