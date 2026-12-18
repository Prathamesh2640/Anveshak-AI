from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from anveshak.core.common.files import RouterConfig, check_quotas, load_quotas, load_router

ROOT = Path(__file__).parents[2]
BREAKER = {"failure_threshold": 5, "window_s": 30, "open_s": 60}
CACHE = {"l2": {"cosine_ge": 0.95, "ttl_s": 86400, "max_entries": 200}}
GOVERNOR = {"batch_share": 0.3, "floor": 0.2}


def router(tiers=None, nodes=None, providers=None) -> dict:
    """A small router: Groq (kept private) and Gemini (trains on what it is sent)."""
    return {
        "tiers": tiers
        or {
            "T1": {"models": [{"provider": "groq", "id": "m1"}], "max_out_tokens": 100},
            "TP": {"models": [{"provider": "gemini", "id": "g1"}], "max_out_tokens": 100},
        },
        "nodes": nodes
        or {
            "intent": {"default": "T1", "temperature": 0, "json": True, "timeout_ms": 1500},
            "card": {"default": "TP", "temperature": 0, "json": True, "timeout_ms": 8000},
        },
        "providers": providers
        or {
            "groq": {"trains_on_data": False},
            "gemini": {"trains_on_data": True},
            "openrouter": {"trains_on_data": True},
        },
        "breaker": BREAKER,
        "cache": CACHE,
        "governor": GOVERNOR,
    }


def with_models(tier: str, *models: dict) -> dict:
    config = router()
    config["tiers"][tier]["models"] = list(models)
    return config


GROQ = {"provider": "groq", "id": "m1"}
GEMINI = {"provider": "gemini", "id": "g1"}


def test_a_small_router_loads():
    assert RouterConfig.model_validate(router()).tiers["T1"].models[0].quota_name() == "groq"


def test_a_model_names_its_own_quota():
    assert (
        RouterConfig.model_validate(with_models("T1", GROQ | {"quota": "groq-big"}))
        .tiers["T1"]
        .models[0]
        .quota_name()
        == "groq-big"
    )


@pytest.mark.parametrize("node", ["intent", "scope", "summary", "anything_new"])
def test_user_text_never_reaches_a_provider_that_trains_on_it_through_the_default_tier(node):
    config = router(nodes={node: {"default": "TP", "temperature": 0, "json": True, "timeout_ms": 1500}})

    with pytest.raises(ValidationError, match="trains on what it is sent"):
        RouterConfig.model_validate(config)


def test_a_fallback_entry_that_trains_is_refused_for_user_text():
    with pytest.raises(ValidationError, match="trains on what it is sent"):
        RouterConfig.model_validate(with_models("T1", GROQ, GEMINI))


def test_an_escalation_tier_that_trains_is_refused_for_user_text():
    config = router()
    config["nodes"]["intent"] |= {"escalate_to": "TP"}

    with pytest.raises(ValidationError, match="trains on what it is sent"):
        RouterConfig.model_validate(config)


def test_public_page_text_may_use_a_provider_that_trains():
    config = with_models("TP", GEMINI, {"provider": "openrouter", "id": "x/y:free"})

    assert RouterConfig.model_validate(config)


@pytest.mark.parametrize("model_id", ["vendor/model", "vendor/model:free:extra", ":free-ish"])
def test_an_openrouter_model_must_be_a_free_one(model_id):
    config = with_models("TP", {"provider": "openrouter", "id": model_id})

    with pytest.raises(ValidationError, match=":free"):
        RouterConfig.model_validate(config)


def test_a_cache_needs_temperature_zero():
    config = router()
    config["nodes"]["intent"] |= {"temperature": 0.2, "cache_ttl_s": 60}

    with pytest.raises(ValidationError, match="temperature 0"):
        RouterConfig.model_validate(config)


def test_a_node_may_cache_at_temperature_zero():
    config = router()
    config["nodes"]["intent"] |= {"cache_ttl_s": 60}

    assert RouterConfig.model_validate(config).nodes["intent"].cache_ttl_s == 60


def test_an_unknown_escalation_tier_is_refused():
    config = router()
    config["nodes"]["intent"] |= {"escalate_to": "T9"}

    with pytest.raises(ValidationError, match="no tier T9"):
        RouterConfig.model_validate(config)


def test_a_price_is_per_million_tokens():
    config = with_models("T1", GROQ | {"price": {"in": 0.1, "out": 0.5}})

    price = RouterConfig.model_validate(config).tiers["T1"].models[0].price
    assert price is not None and (price.in_, price.out) == (0.1, 0.5)


QUOTAS = {
    "llm": {"groq": {"rpm": 1, "rpd": 1, "tpm": 1, "tpd": 1}},
    "search": {"tavily": {"credits": 1, "window": "month"}},
}


@pytest.mark.parametrize("process", ["api", "worker"])
async def test_a_process_does_not_start_with_a_model_whose_quota_is_not_listed(
    process, settings, monkeypatch
):
    from anveshak.api import app
    from anveshak.core.common.files import Quotas
    from anveshak.workers import main

    empty = Quotas(llm={}, search={})
    monkeypatch.setattr(app, "load_quotas", lambda path: empty)
    monkeypatch.setattr(main, "load_quotas", lambda path: empty)

    with pytest.raises(ValueError, match="quota"):
        if process == "api":
            app.create_app(settings)
        else:
            await main.startup({})


def test_every_quota_name_must_exist_in_quotas():
    from anveshak.core.common.files import Quotas

    config = RouterConfig.model_validate(with_models("T1", GROQ, GROQ | {"quota": "groq-big"}))

    with pytest.raises(ValueError, match="groq-big"):
        check_quotas(config, Quotas.model_validate(QUOTAS))


def test_the_committed_configs_agree_with_each_other():
    check_quotas(load_router(ROOT / "config" / "router.yaml"), load_quotas(ROOT / "config" / "quotas.yaml"))


def test_the_committed_router_has_the_breaker_cache_and_governor_sections():
    committed = yaml.safe_load((ROOT / "config" / "router.yaml").read_text(encoding="utf-8"))

    assert {"breaker", "cache", "governor"} <= set(committed)


# the committed router.yaml: every route a node can reach


def _committed():
    root = Path(__file__).parents[2] / "config"
    return load_router(root / "router.yaml"), load_quotas(root / "quotas.yaml")


def _reachable(router: RouterConfig, node: str) -> list[tuple[str, str]]:
    config = router.nodes[node]
    names = [config.default, *([config.escalate_to] if config.escalate_to else [])]
    return [(m.provider, m.id) for name in names for m in router.tiers[name].models]


@pytest.mark.parametrize("node", ["scope", "intent", "summary"])
def test_what_a_person_types_reaches_no_provider_that_trains_on_it(node):
    router, _ = _committed()

    providers = {provider for provider, _ in _reachable(router, node)}

    assert providers and not [p for p in providers if router.providers[p].trains_on_data]


def test_a_card_may_use_gemini_openrouter_and_then_groq_20b():
    router, _ = _committed()

    assert _reachable(router, "card") == [
        ("gemini", "gemini-3.5-flash-lite"),
        ("openrouter", "google/gemma-4-31b-it:free"),
        ("groq", "openai/gpt-oss-20b"),
    ]


def test_summary_and_intent_try_a_stronger_tier_once_and_scope_does_not():
    router, _ = _committed()

    assert [router.nodes[n].escalate_to for n in ("scope", "intent", "summary")] == [None, "T2", "T2"]
    assert (router.nodes["intent"].cache_ttl_s, router.nodes["summary"].cache_ttl_s) == (86400, None)


def test_every_quota_a_route_names_is_listed_and_no_model_is_paid():
    router, quotas = _committed()

    check_quotas(router, quotas)
    models = [m for tier in router.tiers.values() for m in tier.models]
    assert all(m.provider != "openrouter" or m.id.endswith(":free") for m in models)
    assert all(not m.id.startswith("<") for m in models)  # every id is pinned


def test_the_stronger_tier_has_no_numbers_yet_so_the_pool_refuses_it():
    router, quotas = _committed()

    big = quotas.llm["groq-120b"]

    assert (big.rpd, big.tpd) == (None, None)  # the owner reads them from the headers (OW5a)
    assert router.tiers["T2"].models[0].quota_name() == "groq-120b"
