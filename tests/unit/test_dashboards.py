"""The committed Grafana dashboards are the generator's output, and read Prometheus only."""

import json
from pathlib import Path

import yaml

from scripts.dashboards import build
from tests.unit.test_obs import check_metric_names

GRAFANA = Path(__file__).parents[2] / "infra" / "grafana"


def panels() -> list[dict]:
    return [panel for text in build().values() for panel in json.loads(text)["panels"]]


def test_the_committed_dashboards_are_the_generators_output():
    committed = {p.name: p.read_text(encoding="utf-8") for p in (GRAFANA / "dashboards").iterdir()}

    assert committed == build(), "run `uv run python -m scripts.dashboards`"


def test_every_metric_a_panel_names_exists():
    check_metric_names([target["expr"] for panel in panels() for target in panel["targets"]])


def test_grafana_reads_prometheus_only_and_needs_no_password():
    text = (GRAFANA / "provisioning" / "datasources" / "ds.yml").read_text(encoding="utf-8")
    (source,) = yaml.safe_load(text)["datasources"]

    assert source["type"] == "prometheus"
    assert "password" not in text.lower() and "secureJsonData" not in source
    used = {(panel["datasource"]["type"], panel["datasource"]["uid"]) for panel in panels()}
    assert used == {("prometheus", source["uid"])}
