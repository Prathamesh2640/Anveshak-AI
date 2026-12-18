import asyncio
import base64
import runpy
import stat
import subprocess
import sys
from pathlib import Path

import jwt
import pytest
import yaml
from cryptography.hazmat.primitives.serialization import load_pem_private_key
from dotenv import dotenv_values

from anveshak.admin.app import AdminSettings
from anveshak.core.common.config import CoreSettings, Settings
from scripts.gen_env import ADDED, PASSWORDS, add_missing, create

EXAMPLE = Path(__file__).parents[2] / ".env.example"


def test_fills_every_secret_with_distinct_values(tmp_path):
    create(EXAMPLE, tmp_path / ".env")
    env = dotenv_values(tmp_path / ".env")

    passwords = [env[name] for name in PASSWORDS]
    assert all(len(p) >= 32 for p in passwords)
    assert len(set(passwords)) == len(PASSWORDS)
    assert env["DB_NAME"] == "anveshak"  # plain settings are copied unchanged


def test_key_pair_signs_and_verifies(tmp_path):
    create(EXAMPLE, tmp_path / ".env")
    env = dotenv_values(tmp_path / ".env")
    private, public = (base64.b64decode(env[f"JWT_{k}_KEY_B64"]) for k in ("PRIVATE", "PUBLIC"))

    token = jwt.encode({"sid": "x"}, private, algorithm="EdDSA")

    assert jwt.decode(token, public, algorithms=["EdDSA"]) == {"sid": "x"}
    assert env["JWT_KID"]


def test_never_overwrites_existing_secrets(tmp_path):
    (tmp_path / ".env").write_text("keep=me\n")

    with pytest.raises(FileExistsError):
        create(EXAMPLE, tmp_path / ".env")

    assert (tmp_path / ".env").read_text() == "keep=me\n"


def test_the_example_leaves_the_origin_check_off_in_development_with_a_secret_ready(tmp_path):
    create(EXAMPLE, tmp_path / ".env")
    env = dotenv_values(tmp_path / ".env")

    assert env["ENFORCE_ORIGIN_AUTH"] == "false"
    assert "ORIGIN_AUTH_SECRET" in ADDED and len(env["ORIGIN_AUTH_SECRET"] or "") >= 32


def test_the_new_secrets_are_generated_and_distinct(tmp_path):
    create(EXAMPLE, tmp_path / ".env")
    env = dotenv_values(tmp_path / ".env")

    values = [env[name] for name in ADDED]
    assert all(len(value) >= 32 for value in values) and len(set(values)) == len(ADDED)


@pytest.mark.parametrize("old", ["ANV_APP_PASSWORD=x\n", "ANV_APP_PASSWORD=x\nIP_HASH_SECRET=\nADMIN_TOKEN="])
def test_an_old_env_gains_the_new_secrets_and_loses_nothing(tmp_path, old):
    target = tmp_path / ".env"
    target.write_text(old, encoding="utf-8")

    assert add_missing(target) == list(ADDED)
    first = target.read_text(encoding="utf-8")
    env = dotenv_values(target)
    assert first.startswith(old) and env["ANV_APP_PASSWORD"] == "x"
    assert all(len(env[name] or "") >= 32 for name in ADDED)

    assert add_missing(target) == [] and target.read_text(encoding="utf-8") == first


def test_a_grafana_password_is_made_and_never_the_admin_token(tmp_path):
    create(EXAMPLE, tmp_path / ".env")
    env = dotenv_values(tmp_path / ".env")

    assert "GRAFANA_ADMIN_PASSWORD" in ADDED
    assert len(env["GRAFANA_ADMIN_PASSWORD"] or "") >= 32
    assert env["GRAFANA_ADMIN_PASSWORD"] != env["ADMIN_TOKEN"]


# --- production: one file for each service (SEC-A12) ---

ROOT = Path(__file__).parents[2]
DB_ROLES = {"ANV_OWNER_PASSWORD", "ANV_APP_PASSWORD", "ANV_PUB_RO_PASSWORD", "ANV_MAINT_PASSWORD"}
PUBLIC_TEXT_KEYS = {"GEMINI_API_KEY", "OPENROUTER_API_KEY", "GROQ_API_KEY"}
STORES = {"DB_HOST", "ANV_APP_PASSWORD", "REDIS_STATE_HOST", "REDIS_CACHE_HOST", "REDIS_CACHE_PORT"}
EXPECTED = {
    "api.env": STORES
    | PUBLIC_TEXT_KEYS
    | {"ENV", "PUBLIC_BASE_URL", "REDIS_PASSWORD"}
    | {"JWT_PRIVATE_KEY_B64", "JWT_KID", "IP_HASH_SECRET"}  # gitleaks:allow (variable names, not values)
    | {"CANARY_TOKEN_SEED", "ORIGIN_AUTH_SECRET", "ENFORCE_ORIGIN_AUTH", "TURNSTILE_SECRET"}
    | {"TAVILY_API_KEY", "EXA_API_KEY", "CF_ACCOUNT_ID", "CF_AI_TOKEN", "FETCH_USER_AGENT"},
    "worker.env": STORES
    | PUBLIC_TEXT_KEYS
    | {"ENV", "REDIS_PASSWORD", "CANARY_TOKEN_SEED", "FETCH_USER_AGENT", "WORKER_METRICS_BIND"},
    "admin.env": {"DB_HOST", "ANV_MAINT_PASSWORD", "REDIS_STATE_HOST", "REDIS_PASSWORD"}
    | {"ADMIN_TOKEN", "ADMIN_BIND"},
    "migrate.env": {"DB_HOST", "ANV_OWNER_PASSWORD"},
    "postgres.env": DB_ROLES | {"ANV_MONITOR_PASSWORD", "POSTGRES_PASSWORD", "POSTGRES_DB"},
    "redis.env": {"REDIS_PASSWORD"},
    "caddy.env": {"ORIGIN_AUTH_SECRET"},
    "grafana.env": {"GF_SECURITY_ADMIN_PASSWORD"},
    "postgres-exporter.env": {"DATA_SOURCE_NAME"},
    "obs.env": {"TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"},
    "backup.env": {"BACKUP_AGE_PUBLIC_KEY", "BACKUP_RCLONE_REMOTE"},
}
COPIED = {
    "GROQ_API_KEY": "fake-groq",
    "GEMINI_API_KEY": "fake-gemini",
    "TAVILY_API_KEY": "fake-tavily",
    "EXA_API_KEY": "fake-exa",
    "OPENROUTER_API_KEY": "fake-openrouter",
    "CF_ACCOUNT_ID": "fake-account",
    "CF_AI_TOKEN": "fake-cf",
    "TURNSTILE_SECRET": "fake-turnstile",
    "TELEGRAM_BOT_TOKEN": "1:fake-bot",
    "TELEGRAM_CHAT_ID": "-42",
}


def checkout(tmp_path: Path, env: str | None) -> Path:
    """A copy of the script in its own tree, so that no test ever reads a real .env."""
    (tmp_path / "scripts").mkdir()
    script = tmp_path / "scripts" / "gen_env.py"
    script.write_bytes((ROOT / "scripts" / "gen_env.py").read_bytes())
    if env is not None:
        (tmp_path / ".env").write_text(env, encoding="utf-8")
    return script


def run_prod(script: Path, target: Path) -> subprocess.CompletedProcess[str]:
    # -S: no site-packages at all, so anything outside the standard library fails to import
    command = [sys.executable, "-I", "-S", str(script), "--prod", str(target)]
    return subprocess.run(command, check=False, capture_output=True, text=True, timeout=60)


def dev_env(**more: str) -> str:
    """A developer's .env: provider keys to copy, and local secrets and settings that must not travel."""
    local = {
        "ENV": "dev",
        "PUBLIC_BASE_URL": "http://localhost:8000",
        "ANV_APP_PASSWORD": "dev-app-password",
        "REDIS_PASSWORD": "dev-redis-password",
        "IP_HASH_SECRET": "dev-ip-hash-secret",
        "JWT_PRIVATE_KEY_B64": "dev-jwt-key",
        "ADMIN_TOKEN": "dev-admin-token",
        "TURNSTILE_HOSTNAME": "example.com",
        "FAULT_PROVIDER": "groq:500",
        "APP_TAG": "dev",
        "MODEL_DIR": "models",
    }
    return "".join(f"{name}={value}\n" for name, value in (local | COPIED | more).items())


def written(target: Path) -> dict[str, dict[str, str]]:
    return {
        path.name: {name: value or "" for name, value in dotenv_values(path, interpolate=False).items()}
        for path in target.iterdir()
    }


@pytest.fixture
def prod(tmp_path) -> tuple[Path, dict[str, dict[str, str]], str]:
    target = tmp_path / "out"
    done = run_prod(checkout(tmp_path, dev_env()), target)
    assert done.returncode == 0, done.stderr
    return target, written(target), done.stdout + done.stderr


def test_each_service_gets_exactly_its_own_names(prod):
    _, files, _ = prod
    assert {name: set(values) for name, values in files.items()} == EXPECTED


def test_secrets_are_fresh_long_and_shared_only_where_two_ends_must_agree(prod):
    _, files, _ = prod
    api, worker, postgres = files["api.env"], files["worker.env"], files["postgres.env"]

    assert len(bytes.fromhex(api["ORIGIN_AUTH_SECRET"])) == 32
    assert files["caddy.env"]["ORIGIN_AUTH_SECRET"] == api["ORIGIN_AUTH_SECRET"]
    assert api["ANV_APP_PASSWORD"] == worker["ANV_APP_PASSWORD"] == postgres["ANV_APP_PASSWORD"]
    assert files["admin.env"]["ANV_MAINT_PASSWORD"] == postgres["ANV_MAINT_PASSWORD"]
    assert files["migrate.env"]["ANV_OWNER_PASSWORD"] == postgres["ANV_OWNER_PASSWORD"]
    assert api["REDIS_PASSWORD"] == worker["REDIS_PASSWORD"] == files["redis.env"]["REDIS_PASSWORD"]
    assert files["admin.env"]["REDIS_PASSWORD"] == api["REDIS_PASSWORD"]
    assert files["postgres-exporter.env"]["DATA_SOURCE_NAME"] == (
        f"postgresql://anv_monitor:{postgres['ANV_MONITOR_PASSWORD']}@postgres:5432/anveshak?sslmode=disable"
    )

    distinct = [postgres[name] for name in (*DB_ROLES, "ANV_MONITOR_PASSWORD", "POSTGRES_PASSWORD")]
    distinct += [api[name] for name in ("REDIS_PASSWORD", "IP_HASH_SECRET", "CANARY_TOKEN_SEED")]
    distinct += [api["ORIGIN_AUTH_SECRET"], files["admin.env"]["ADMIN_TOKEN"]]
    distinct.append(files["grafana.env"]["GF_SECURITY_ADMIN_PASSWORD"])
    assert len(set(distinct)) == len(distinct) and all(len(value) >= 64 for value in distinct)


def test_the_session_key_made_without_any_library_signs_and_verifies(prod):
    _, files, _ = prod
    private = base64.b64decode(files["api.env"]["JWT_PRIVATE_KEY_B64"])
    key = load_pem_private_key(private, password=None)

    token = jwt.encode({"sid": "x"}, private, algorithm="EdDSA")

    assert jwt.decode(token, key.public_key(), algorithms=["EdDSA"]) == {"sid": "x"}
    assert files["api.env"]["JWT_KID"]


def test_outside_keys_are_copied_and_nothing_local_travels(prod):
    _, files, _ = prod
    for values in files.values():
        for name in COPIED.keys() & values.keys():
            assert values[name] == COPIED[name], name
    every = "".join(value or "" for values in files.values() for value in values.values())
    assert "dev-" not in every and "localhost" not in every and "groq:500" not in every


def test_the_production_settings(prod):
    _, files, _ = prod
    api, worker, admin = files["api.env"], files["worker.env"], files["admin.env"]

    assert (api["ENV"], api["ENFORCE_ORIGIN_AUTH"], worker["ENV"]) == ("prod", "true", "prod")
    assert api["PUBLIC_BASE_URL"] == "https://anveshak-ai.pages.dev"
    assert (api["DB_HOST"], api["REDIS_STATE_HOST"], api["REDIS_CACHE_HOST"]) == (
        "postgres",
        "redis-state",
        "redis-cache",
    )
    assert api["REDIS_CACHE_PORT"] == "6379"  # inside the network; the default is the dev host's 6380
    assert worker["WORKER_METRICS_BIND"] == "0.0.0.0"  # Prometheus is another container
    assert admin["ADMIN_BIND"] == "172.31.1.10"
    assert files["postgres.env"]["POSTGRES_DB"] == "anveshak"
    assert files["backup.env"] == {
        "BACKUP_AGE_PUBLIC_KEY": "",  # setup.sh asks for it; a private key is never here
        "BACKUP_RCLONE_REMOTE": "gdrive:anveshak-backups",
    }


@pytest.mark.parametrize(
    "file, settings, stand_ins",
    [
        ("api.env", Settings, {}),
        ("worker.env", CoreSettings, {}),
        # the container's own address, which allowed_bind learns with the production stack
        ("admin.env", AdminSettings, {"admin_bind": "127.0.0.1"}),
        ("migrate.env", None, {}),  # migrations/env.py holds its own class
    ],
)
def test_each_service_starts_from_its_own_file_and_reads_every_name_in_it(
    prod, monkeypatch, file, settings, stand_ins
):
    target, files, _ = prod
    if settings is None:
        monkeypatch.setattr(asyncio, "run", lambda coroutine: coroutine.close())  # load it, run nothing
        settings = runpy.run_path(str(ROOT / "migrations" / "env.py"))["OwnerSettings"]
    for name in settings.model_fields:  # only the file speaks
        monkeypatch.delenv(name.upper(), raising=False)

    loaded = settings(_env_file=target / file, **stand_ins)

    assert {name.upper() for name in loaded.model_fields_set} == set(files[file])


def test_postgres_gets_the_names_its_image_reads(prod):
    _, files, _ = prod
    compose = yaml.safe_load((ROOT / "infra" / "compose.dev.yml").read_text(encoding="utf-8"))

    assert set(files["postgres.env"]) == set(compose["services"]["postgres"]["environment"])


def test_the_worker_gets_the_keys_of_the_tier_that_makes_cards(prod):
    _, files, _ = prod
    router = yaml.safe_load((ROOT / "config" / "router.yaml").read_text(encoding="utf-8"))
    tier = router["tiers"][router["nodes"]["card"]["default"]]["models"]

    keys = {name for name in files["worker.env"] if name.endswith(("_API_KEY", "_TOKEN"))}

    assert keys == {f"{model['provider'].upper()}_API_KEY" for model in tier}


def test_no_value_is_printed(prod):
    _, files, output = prod
    for values in files.values():
        for name, value in values.items():
            if value and ("PASSWORD" in name or "SECRET" in name or "KEY" in name or "TOKEN" in name):
                assert value not in output, name


def test_without_an_env_the_outside_keys_stay_empty_and_are_named(tmp_path):
    done = run_prod(checkout(tmp_path, None), tmp_path / "out")

    assert done.returncode == 0, done.stderr
    assert written(tmp_path / "out")["api.env"]["GROQ_API_KEY"] == ""
    assert "GROQ_API_KEY" in done.stdout and "TURNSTILE_SECRET" in done.stdout


def test_the_always_pass_bot_check_secret_is_reported(tmp_path):
    env = dev_env(TURNSTILE_SECRET="1x0000000000000000000000000000000AA")

    done = run_prod(checkout(tmp_path, env), tmp_path / "out")

    assert done.returncode == 0 and "test secret" in done.stdout


def test_values_written_by_hand_are_read_like_dotenv_reads_them(tmp_path):
    env = (
        'GROQ_API_KEY="quoted-key"\n'
        "export GEMINI_API_KEY = spaced-key   # a note\n"
        "EXA_API_KEY= # nothing yet\n"
        "PUBLIC_BASE_URL=https://anveshak-ai-x1.pages.dev\n"
    )

    done = run_prod(checkout(tmp_path, env), tmp_path / "out")

    assert done.returncode == 0, done.stderr
    api = written(tmp_path / "out")["api.env"]
    assert (api["GROQ_API_KEY"], api["GEMINI_API_KEY"], api["EXA_API_KEY"]) == (
        "quoted-key",
        "spaced-key",
        "",
    )
    assert api["PUBLIC_BASE_URL"] == "https://anveshak-ai-x1.pages.dev"


def test_a_value_that_compose_would_rewrite_is_refused_by_name_before_anything_is_written(tmp_path):
    done = run_prod(checkout(tmp_path, dev_env(EXA_API_KEY="ab$HOME")), tmp_path / "out")

    assert done.returncode != 0 and "EXA_API_KEY" in done.stderr
    assert "ab$HOME" not in done.stdout + done.stderr
    assert not (tmp_path / "out").exists()


def test_an_existing_directory_is_refused(tmp_path):
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "api.env").write_text("keep=me\n")

    done = run_prod(checkout(tmp_path, dev_env()), tmp_path / "out")

    assert done.returncode != 0 and "exists" in done.stderr
    assert [path.name for path in (tmp_path / "out").iterdir()] == ["api.env"]
    assert (tmp_path / "out" / "api.env").read_text() == "keep=me\n"


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no file modes")
def test_only_the_owner_can_read_the_files(prod):
    target, _, _ = prod

    assert stat.S_IMODE(target.stat().st_mode) == 0o700
    assert {stat.S_IMODE(path.stat().st_mode) for path in target.iterdir()} == {0o600}
