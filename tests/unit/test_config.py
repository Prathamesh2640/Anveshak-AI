import subprocess
from pathlib import Path

import pytest
from pydantic import ValidationError

from anveshak.core.common.config import CoreSettings, Settings
from anveshak.core.common.files import load_quotas, load_retrieval, load_router

ROOT = Path(__file__).parents[2]


def test_provider_keys_are_empty_until_set_and_never_printed(settings):
    assert settings.groq_api_key.get_secret_value() == ""

    keyed = settings.model_copy(update={"tavily_api_key": type(settings.groq_api_key)("tvly-secret")})

    assert "tvly-secret" not in repr(keyed)


def test_the_committed_configs_load():
    router = load_router(ROOT / "config" / "router.yaml")
    quotas = load_quotas(ROOT / "config" / "quotas.yaml")

    assert router.nodes["summary"].default in router.tiers
    assert router.tiers[router.nodes["summary"].default].models[0].provider == "groq"
    assert router.providers["groq"].trains_on_data is False
    assert set(quotas.search) == {"tavily", "exa"}
    for tier in router.tiers.values():  # a live run refuses an unpinned model or an unmeasured quota
        assert not any(model.id.startswith("<") for model in tier.models)
    assert all(quotas.llm["groq"].model_dump().values())
    gemini = quotas.llm["gemini"]  # without all three, every card is built without the model
    assert gemini.rpm and gemini.rpd and gemini.tpm
    assert set(router.nodes) == {"summary", "scope", "intent", "card"}
    # only public page text goes to a provider that trains on what it is sent
    assert router.providers["gemini"].trains_on_data is True
    trained_on = {  # through the default tier, the escalation tier and every fallback
        name
        for name, node in router.nodes.items()
        for tier_name in (node.default, node.escalate_to)
        if tier_name
        for model in router.tiers[tier_name].models
        if router.providers[model.provider].trains_on_data
    }
    assert trained_on == {"card"}
    assert all(quota.credits and quota.window for quota in quotas.search.values())


@pytest.mark.parametrize(
    "load, name",
    [(load_router, "router.yaml"), (load_quotas, "quotas.yaml"), (load_retrieval, "retrieval.yaml")],
)
def test_an_unknown_setting_is_refused_rather_than_ignored(tmp_path, load, name):
    changed = tmp_path / name
    changed.write_text(
        (ROOT / "config" / name).read_text(encoding="utf-8") + "\nsurprise: 1\n", encoding="utf-8"
    )

    with pytest.raises(ValidationError):
        load(changed)


def test_recordings_and_working_files_never_reach_git():
    paths = ["evals/recordings/x.json", "evals/work/x.jsonl"]

    result = subprocess.run(
        ["git", "check-ignore", *paths], cwd=ROOT, capture_output=True, text=True, check=False
    )

    assert result.stdout.split() == paths


@pytest.mark.parametrize("name", ["ip_hash_secret", "canary_token_seed"])
@pytest.mark.parametrize("value", [None, "", "x" * 31])
def test_the_hashing_secrets_are_required_and_long(name, value):
    given = {"anv_app_password": "p", "jwt_private_key_b64": "k", "jwt_kid": "k"}
    given |= {"ip_hash_secret": "a" * 32, "canary_token_seed": "b" * 32}
    given.pop(name) if value is None else given.update({name: value})

    with pytest.raises(ValidationError) as refused:
        Settings(_env_file=None, **given)  # type: ignore[arg-type]

    assert name in str(refused.value) and "a" * 32 not in str(refused.value)


def test_the_admin_token_is_not_a_setting_of_the_application():
    assert not [name for name in Settings.model_fields if "admin" in name]  # SEC-A12


def test_a_missing_setting_does_not_print_the_secrets_beside_it():
    with pytest.raises(ValidationError) as refused:
        Settings(_env_file=None, anv_app_password="fake-secret-value-0123456789")  # type: ignore[call-arg]

    assert "fake" not in str(refused.value) and "0123456789" not in str(refused.value)


def _settings(**more):
    given = {"anv_app_password": "p", "jwt_private_key_b64": "k", "jwt_kid": "k"}
    given |= {"ip_hash_secret": "a" * 32, "canary_token_seed": "b" * 32, "env": "dev"}
    return Settings(_env_file=None, **given | more)  # type: ignore[arg-type]


def test_the_new_provider_settings_default_to_off():
    settings = _settings()

    assert settings.openrouter_api_key.get_secret_value() == ""
    assert (settings.cf_account_id, settings.llama_url, settings.fault_provider) == ("", "", "")
    assert (settings.max_inflight_searches, settings.worker_metrics_bind) == (20, "127.0.0.1")
    assert settings.worker_metrics_port == 9101


@pytest.mark.parametrize("spec", ["groq:500", "gemini:timeout", "groq:429"])
def test_a_fault_drill_is_allowed_on_a_developer_machine(spec):
    assert _settings(env="dev", fault_provider=spec).fault_provider == spec


@pytest.mark.parametrize("env", ["prod", "staging"])
def test_a_fault_drill_is_refused_anywhere_but_dev(env):
    with pytest.raises(ValidationError):
        _settings(env=env, fault_provider="groq:500")


@pytest.mark.parametrize("spec", ["groq", "groq:404", ":500", "groq:500:x", "Groq:500"])
def test_a_fault_drill_must_name_a_provider_and_a_fault(spec):
    with pytest.raises(ValidationError):
        _settings(env="dev", fault_provider=spec)


@pytest.mark.parametrize("url", ["file:///x", "ftp://x", "localhost:8080", "javascript:1"])
def test_the_local_model_url_must_be_http(url):
    with pytest.raises(ValidationError):
        _settings(llama_url=url)


def test_the_local_model_url_may_be_http_or_https():
    assert _settings(llama_url="http://127.0.0.1:8080").llama_url == "http://127.0.0.1:8080"


@pytest.mark.parametrize("account", ["a/../b", "a b", "a?x=1", "a#"])
def test_the_cloudflare_account_id_goes_into_a_url_so_it_is_plain(account):
    with pytest.raises(ValidationError):
        _settings(cf_account_id=account)


def test_the_application_holds_no_telegram_or_grafana_setting():
    assert not [name for name in Settings.model_fields if name.startswith(("telegram", "grafana"))]


# --- the worker's settings, and what a production process refuses ---

PROD = {
    "env": "prod",
    "enforce_origin_auth": True,
    "origin_auth_secret": "o" * 32,
    "public_base_url": "https://anveshak.example",
}
ALWAYS_PASSES = "1x0000000000000000000000000000000AA"  # Cloudflare's published test secret
API_ONLY = ("jwt_", "ip_hash", "turnstile", "origin", "public_base_url", "admin")


def test_the_worker_starts_without_any_secret_of_the_api(monkeypatch):
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)

    worker = CoreSettings(_env_file=None, anv_app_password="p", canary_token_seed="b" * 32)  # type: ignore[call-arg]

    assert worker.env == "prod"  # nothing of the api's is asked of it, in production either
    assert not [name for name in CoreSettings.model_fields if name.startswith(API_ONLY)]


def test_the_api_does_not_start_without_the_signing_key(monkeypatch):
    monkeypatch.delenv("JWT_PRIVATE_KEY_B64", raising=False)
    given = {"env": "dev", "anv_app_password": "p", "jwt_kid": "k"}
    given |= {"ip_hash_secret": "a" * 32, "canary_token_seed": "b" * 32}

    with pytest.raises(ValidationError, match="jwt_private_key_b64"):
        Settings(_env_file=None, **given)  # type: ignore[arg-type]


def test_a_safe_production_process_starts():
    assert _settings(**PROD).enforce_origin_auth


@pytest.mark.parametrize("env", ["prod", "staging", ""])
@pytest.mark.parametrize(
    "unsafe, named",
    [
        ({"enforce_origin_auth": False}, "ENFORCE_ORIGIN_AUTH"),
        ({"origin_auth_secret": ""}, "ORIGIN_AUTH_SECRET"),
        ({"origin_auth_secret": "s" * 31}, "ORIGIN_AUTH_SECRET"),
        ({"public_base_url": "http://anveshak.example"}, "PUBLIC_BASE_URL"),
        ({"turnstile_secret": ALWAYS_PASSES}, "TURNSTILE_SECRET"),
        ({"fault_provider": "groq:500"}, "fault_provider"),
    ],
)
def test_an_unsafe_production_process_is_refused_and_told_why(env, unsafe, named):
    with pytest.raises(ValidationError) as refused:
        _settings(**PROD | {"env": env} | unsafe)

    said = str(refused.value)
    assert named in said
    assert not [value for value in ("1x000", "s" * 31, "o" * 32, "a" * 32) if value in said]


def test_development_needs_none_of_it():
    settings = _settings(turnstile_secret=ALWAYS_PASSES)

    assert settings.enforce_origin_auth is False
    assert settings.origin_auth_secret.get_secret_value() == ""
    assert settings.public_base_url == "http://localhost:8000"


def test_an_origin_check_is_never_switched_on_with_a_short_secret():
    with pytest.raises(ValidationError, match="ORIGIN_AUTH_SECRET"):
        _settings(enforce_origin_auth=True, origin_auth_secret="s" * 31)
