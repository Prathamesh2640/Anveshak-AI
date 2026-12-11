import base64
from pathlib import Path

import jwt
import pytest
from dotenv import dotenv_values

from scripts.gen_env import PASSWORDS, create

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
