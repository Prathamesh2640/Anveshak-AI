"""The alert rules name metrics that exist and are each tested, and the Telegram token stays in its own file.

The rules themselves are run by `promtool test rules infra/prometheus/alerts.test.yml` (CI job obs-config).
"""

import os
import re
import stat
from pathlib import Path

import pytest
import yaml
from prometheus_client import REGISTRY

import anveshak.admin.app
import anveshak.admin.purge
import anveshak.api.app
import anveshak.core.gateway.breaker
import anveshak.workers.ingest
import anveshak.workers.metrics  # noqa: F401 - imported for the metrics they register
from scripts.obs import render

ROOT = Path(__file__).parents[2]
PROMETHEUS = ROOT / "infra" / "prometheus"

LATER_STAGES = {"anv_model_drift_psi"}  # stage 10

_SUFFIXES = {"counter": ("_total",), "histogram": ("_bucket", "_count", "_sum")}
FAKE = {"TELEGRAM_BOT_TOKEN": "123456:fake-token-for-tests", "TELEGRAM_CHAT_ID": "-100200300"}


def defined_names() -> set[str]:
    return {
        family.name + suffix for family in REGISTRY.collect() for suffix in _SUFFIXES.get(family.type, ("",))
    }


def check_metric_names(queries: list[str]) -> None:
    used = set(re.findall(r"\banv_[a-z0-9_]+", " ".join(queries)))
    assert used, "no metric of ours is queried"
    assert used - defined_names() - LATER_STAGES == set()


def rules() -> list[dict]:
    groups = yaml.safe_load((PROMETHEUS / "alerts.yml").read_text(encoding="utf-8"))["groups"]
    return [rule for group in groups for rule in group["rules"]]


def test_every_metric_a_rule_names_exists():
    check_metric_names([rule["expr"] for rule in rules()])


def test_every_rule_is_tested_firing_and_silent():
    tests = yaml.safe_load((PROMETHEUS / "alerts.test.yml").read_text(encoding="utf-8"))["tests"]
    cases = [case for test in tests for case in test["alert_rule_test"]]

    names = {rule["alert"] for rule in rules()}

    assert {case["alertname"] for case in cases if case["exp_alerts"]} == names
    assert {case["alertname"] for case in cases if not case["exp_alerts"]} == names


def test_annotations_quote_no_label_but_route_provider_and_quota():
    for rule in rules():
        said = " ".join(rule["annotations"].values())
        assert set(re.findall(r"\$labels\.(\w+)", said)) <= {"route", "provider", "quota"}, rule["alert"]
        assert rule["labels"]["severity"] in ("page", "ticket")


def env_file(tmp_path: Path, **values: str) -> Path:
    path = tmp_path / "env"
    path.write_text("".join(f"{name}={value}\n" for name, value in values.items()), encoding="utf-8")
    return path


def config(out: Path) -> dict:
    return yaml.safe_load((out / "alertmanager.yml").read_text(encoding="utf-8"))


@pytest.mark.parametrize("values", [{}, {"TELEGRAM_BOT_TOKEN": "", "TELEGRAM_CHAT_ID": ""}])
def test_without_telegram_the_alerts_are_dropped_and_no_token_file_is_left(tmp_path, values):
    render(env_file(tmp_path, **FAKE), tmp_path)

    render(env_file(tmp_path, **values), tmp_path)

    rendered = config(tmp_path)
    assert rendered["receivers"] == [{"name": "drop"}] and rendered["route"]["receiver"] == "drop"
    assert not (tmp_path / "tg_token").exists()


def test_with_telegram_the_token_is_in_its_own_file_only(tmp_path, capsys):
    render(env_file(tmp_path, **FAKE), tmp_path)

    (receiver,) = config(tmp_path)["receivers"]
    assert receiver["telegram_configs"] == [
        {"bot_token_file": "/etc/alertmanager/tg_token", "chat_id": -100200300, "send_resolved": True}
    ]
    assert FAKE["TELEGRAM_BOT_TOKEN"] not in (tmp_path / "alertmanager.yml").read_text(encoding="utf-8")
    assert (tmp_path / "tg_token").read_text(encoding="utf-8") == FAKE["TELEGRAM_BOT_TOKEN"]
    printed = capsys.readouterr()
    assert not [value for value in FAKE.values() if value in printed.out + printed.err]
    if os.name == "posix":  # Windows has no modes; CI runs on Linux
        assert stat.S_IMODE((tmp_path / "tg_token").stat().st_mode) == 0o600


@pytest.mark.parametrize(
    "values",
    [
        {"TELEGRAM_BOT_TOKEN": FAKE["TELEGRAM_BOT_TOKEN"]},
        {"TELEGRAM_CHAT_ID": "1"},
        FAKE | {"TELEGRAM_CHAT_ID": "1\n    api_url: http://elsewhere.example"},
        FAKE | {"TELEGRAM_CHAT_ID": "@channel"},
    ],
    ids=["no chat", "no token", "a chat that adds settings", "a name for a chat"],
)
def test_half_or_malformed_settings_are_refused_and_never_echoed(tmp_path, values):
    target = tmp_path / "env"
    target.write_text("".join(f'{name}="{value}"\n' for name, value in values.items()), encoding="utf-8")

    with pytest.raises(SystemExit) as refused:
        render(target, tmp_path)

    assert not [value for value in values.values() if value in str(refused.value) and len(value) > 1]
    assert not (tmp_path / "alertmanager.yml").exists()
