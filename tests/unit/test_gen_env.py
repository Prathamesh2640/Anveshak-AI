import base64
from pathlib import Path

import jwt
import pytest
from dotenv import dotenv_values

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
