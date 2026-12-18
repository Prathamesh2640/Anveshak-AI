"""Writes the Grafana dashboards: `uv run python -m scripts.dashboards`. Edit this, not the JSON."""

import json
from pathlib import Path

OUT = Path(__file__).parents[1] / "infra" / "grafana" / "dashboards"
DATASOURCE = {"type": "prometheus", "uid": "prometheus"}

# a panel is (title, unit, (query, legend), ...)
Panel = tuple


def legend(label: str) -> str:
    return "{{" + label + "}}"


def rate(metric: str, by: str, window: str = "5m") -> tuple[str, str]:
    return f"sum by ({by}) (rate({metric}[{window}]))", legend(by)


def count(metric: str, by: str, window: str = "1h") -> tuple[str, str]:
    return f"sum by ({by}) (increase({metric}[{window}]))", legend(by)


def quantiles(histogram: str, by: str = "") -> list[tuple[str, str]]:
    labels, named = (f"le, {by}", f" {legend(by)}") if by else ("le", "")
    return [
        (
            f"histogram_quantile({q}, sum by ({labels}) (rate({histogram}_bucket[15m])))",
            f"p{round(q * 100)}{named}",
        )
        for q in (0.5, 0.95)
    ]


REQUESTS = "anv_request_duration_seconds_count"
SEARCHED = f'{REQUESTS}{{job="api",route="/v1/search",status="200"}}'
SPENT = "anv_llm_shadow_cost_usd_total"

DASHBOARDS: dict[str, tuple[str, list[Panel]]] = {
    "overview": (
        "Overview",
        [
            ("Requests by route", "reqps", rate(REQUESTS, "route")),
            (
                "Server errors by route",
                "percentunit",
                (
                    (
                        f'sum by (route) (rate({REQUESTS}{{status=~"5.."}}[5m]))'
                        f" / sum by (route) (rate({REQUESTS}[5m]))"
                    ),
                    "{{route}}",
                ),
            ),
            ("Request time by route", "s", *quantiles("anv_request_duration_seconds", "route")),
            ("Searches by state", "reqps", rate("anv_state_total", "state", "15m")),
        ],
    ),
    "pipeline": (
        "Pipeline",
        [
            ("Stage time", "s", *quantiles("anv_stage_duration_seconds", "stage")),
            ("Time to the first card", "s", *quantiles("anv_first_card_seconds")),
        ],
    ),
    "llm": (
        "LLM and router",
        [
            ("Model calls by tier", "reqps", rate("anv_llm_calls_total", "tier")),
            ("Model calls by provider", "reqps", rate("anv_llm_calls_total", "provider")),
            ("Model calls by outcome", "reqps", rate("anv_llm_calls_total", "status")),
            (
                "Routes",
                "reqps",
                ("sum by (node, route) (rate(anv_llm_routes_total[15m]))", "{{node}} {{route}}"),
            ),
            ("Cache hits by layer", "reqps", rate("anv_cache_hits_total", "layer", "15m")),
            (
                "Searches that shared one run",
                "reqps",
                ("sum(rate(anv_single_flight_collapsed_total[15m]))", "shared"),
            ),
            ("Shadow cost in the last day", "currencyUSD", count(SPENT, "provider", "1d")),
            (
                "Shadow cost per search, over a day",
                "currencyUSD",
                (f'sum(increase({SPENT}{{job="api"}}[1d])) / sum(increase({SEARCHED}[1d]))', "per search"),
            ),
            ("Circuits opened in the last hour", "short", count("anv_circuit_opened_total", "quota")),
        ],
    ),
    "quotas": (
        "Quotas",
        [
            (
                "Day's model budget left",
                "percentunit",
                ("min by (quota) (anv_llm_pool_remaining_ratio)", "{{quota}}"),
            ),
            (
                "Provider's requests left, by its own headers",
                "percentunit",
                ("min by (provider) (anv_provider_quota_remaining_ratio)", "{{provider}}"),
            ),
            (
                "On course to run out today",
                "percentunit",
                ("max by (quota) (anv_forecast_exhaust_probability)", "{{quota}}"),
            ),
            (
                "Calls the budget refused in the last hour",
                "short",
                count("anv_llm_pool_refused_total", "provider"),
            ),
        ],
    ),
    "abuse": (
        "Abuse and limits",
        [
            ("Requests refused by a limit, last hour", "short", count("anv_plan_limit_hits_total", "limit")),
            ("Bot checks, last hour", "short", count("anv_botcheck_total", "result")),
            ("Bans, last hour", "short", count("anv_bans_total", "action")),
            ("Texts carrying instructions, last hour", "short", count("anv_injection_flags_total", "where")),
        ],
    ),
    "quality": (
        "Quality",
        [
            (
                "Share of searches by state",
                "percentunit",
                (
                    (
                        "sum by (state) (increase(anv_state_total[1h]))"
                        " / ignoring (state) group_left sum(increase(anv_state_total[1h]))"
                    ),
                    "{{state}}",
                ),
            ),
            (
                "Summary bullets without a verified quote",
                "percentunit",
                (
                    "sum(rate(anv_quote_verify_fail_total[1h])) / sum(rate(anv_summary_bullets_total[1h]))",
                    "unproven",
                ),
            ),
            ("Feedback in the last day", "short", count("anv_feedback_total", "kind", "1d")),
        ],
    ),
    "infra": (
        "Infra",
        [
            (
                "Host memory used",
                "percentunit",
                ("1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes", "memory"),
            ),
            (
                "Host CPU used",
                "percentunit",
                ('1 - avg(rate(node_cpu_seconds_total{mode="idle"}[5m]))', "cpu"),
            ),
            (
                "Host disk used",
                "percentunit",
                (
                    '1 - node_filesystem_avail_bytes{mountpoint="/"} / node_filesystem_size_bytes{mountpoint="/"}',
                    "disk",
                ),
            ),
            ("Postgres and Redis answering", "short", ("pg_up", "postgres"), ("redis_up", "{{instance}}")),
            ("Postgres connections", "short", ("sum by (state) (pg_stat_activity_count)", "{{state}}")),
            ("Database size", "bytes", ('pg_database_size_bytes{datname="anveshak"}', "anveshak")),
            ("Redis memory", "bytes", ("redis_memory_used_bytes", "{{instance}}")),
            ("Redis keys evicted", "ops", ("rate(redis_evicted_keys_total[5m])", "{{instance}}")),
            ("Oldest queued job has waited", "s", ("anv_queue_lag_seconds", "lag")),
        ],
    ),
}


def panel(index: int, title: str, unit: str, *queries: tuple[str, str]) -> dict:
    return {
        "id": index + 1,
        "type": "timeseries",
        "title": title,
        "datasource": DATASOURCE,
        "gridPos": {"h": 8, "w": 12, "x": 12 * (index % 2), "y": 8 * (index // 2)},
        "fieldConfig": {"defaults": {"unit": unit}, "overrides": []},
        "targets": [
            {"refId": chr(ord("A") + n), "expr": expr, "legendFormat": legend}
            for n, (expr, legend) in enumerate(queries)
        ],
    }


def build() -> dict[str, str]:
    """File name to file content."""
    return {
        f"{name}.json": json.dumps(
            {
                "uid": f"anv-{name}",
                "title": title,
                "tags": ["anveshak"],
                "schemaVersion": 39,
                "time": {"from": "now-24h", "to": "now"},
                "refresh": "30s",
                "panels": [panel(index, *spec) for index, spec in enumerate(specs)],
            },
            indent=2,
        )
        + "\n"
        for name, (title, specs) in DASHBOARDS.items()
    }


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for name, text in build().items():
        (OUT / name).write_text(text, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
