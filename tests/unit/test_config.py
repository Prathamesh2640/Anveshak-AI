import subprocess
from pathlib import Path

import pytest
from pydantic import ValidationError

from anveshak.core.common.config import Settings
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
    assert set(router.nodes) == {"summary", "scope", "intent", "card"}
    # only public page text goes to a provider that trains on what it is sent
    assert router.providers["gemini"].trains_on_data is True
    trained_on = {
        name
        for name, node in router.nodes.items()
        for model in router.tiers[node.default].models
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
