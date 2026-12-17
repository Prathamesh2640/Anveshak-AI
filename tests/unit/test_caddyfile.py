"""The reverse proxy in front of the api. `caddy validate` in CI checks that it loads; this checks what it says."""

import re
from pathlib import Path

ROOT = Path(__file__).parents[2]
FILE = ROOT / "infra" / "caddy" / "Caddyfile"


def lines() -> list[str]:
    text = FILE.read_text(encoding="utf-8")
    return [line.strip() for line in text.splitlines() if not line.strip().startswith("#")]


def test_only_the_public_paths_are_proxied() -> None:
    assert "@api path /v1/* /healthz /readyz /openapi.json /docs" in lines()
    proxies = [line for line in lines() if line.startswith("reverse_proxy")]
    assert proxies == ["reverse_proxy @api api:8000 {"]
    assert not any("/metrics" in line for line in lines())


def test_the_secret_is_checked_before_anything_else_can_answer() -> None:
    found = lines()
    assert "@noauth not header X-Origin-Auth {env.ORIGIN_AUTH_SECRET}" in found
    block = found[found.index("route {") :]
    first = next(line for line in block if line.startswith(("respond", "reverse_proxy")))
    assert first == "respond @noauth 403"
    assert "respond 404" in block


def test_an_empty_secret_is_a_parse_error() -> None:
    """`vars` needs a name and a value. An empty variable leaves no value, so Caddy refuses to load."""
    assert "vars origin_secret {$ORIGIN_AUTH_SECRET}" in lines()


def test_bodies_are_capped_and_the_server_is_not_named() -> None:
    assert "max_size 64KB" in lines()
    assert "header -Server" in lines()
    assert "lb_try_duration 30s" in lines()


def test_no_logger_writes_headers_query_strings_or_addresses() -> None:
    text = "\n".join(lines())
    loggers = text.count("log {")
    assert loggers == 2  # the default logger (error logs) and the site's access log
    assert text.count("import quiet") == loggers
    for field in ("headers delete", "remote_ip delete", "client_ip delete"):
        assert f"request>{field}" in text
    assert "resp_headers delete" in text
    assert re.search(r'request>uri regexp "\\\?\.\*" ""', text)


def test_ci_loads_the_file_and_proves_it_refuses_an_empty_secret() -> None:
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "caddy validate --config /etc/caddy/Caddyfile" in ci
    assert "-e ORIGIN_AUTH_SECRET= " in ci
    assert re.search(r"caddy:2-alpine@sha256:[0-9a-f]{64}", ci)
