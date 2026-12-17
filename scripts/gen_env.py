"""Writes .env from .env.example and generates every secret. Refuses to overwrite an existing .env.

`--add-missing` appends the secrets a newer version needs to an existing .env and touches no other line.
"""

import argparse
import base64
import secrets
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

PASSWORDS = (
    "PG_SUPERUSER_PASSWORD",
    "ANV_OWNER_PASSWORD",
    "ANV_APP_PASSWORD",
    "ANV_PUB_RO_PASSWORD",
    "ANV_MAINT_PASSWORD",
    "ANV_MONITOR_PASSWORD",
)
# for address hashing and cache keys, the prompt canaries, the admin listener, and Grafana's admin login
ADDED = ("IP_HASH_SECRET", "CANARY_TOKEN_SEED", "ADMIN_TOKEN", "GRAFANA_ADMIN_PASSWORD")


def _secrets() -> dict[str, str]:
    key = Ed25519PrivateKey.generate()
    private = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    public = key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return {
        **{name: secrets.token_urlsafe(32) for name in (*PASSWORDS, *ADDED)},
        "JWT_PRIVATE_KEY_B64": base64.b64encode(private).decode(),
        "JWT_PUBLIC_KEY_B64": base64.b64encode(public).decode(),
        "JWT_KID": secrets.token_hex(8),
    }


def create(example: Path, target: Path) -> None:
    values = _secrets()
    lines = []
    for line in example.read_text(encoding="utf-8").splitlines():
        name = line.split("=", 1)[0]
        lines.append(f"{name}={values[name]}" if name in values and line == f"{name}=" else line)
    with target.open("x", encoding="utf-8", newline="\n") as out:  # "x": never overwrite
        out.write("\n".join(lines) + "\n")


def add_missing(target: Path) -> list[str]:
    """The secrets appended. A name that already holds a value is left alone."""
    text = target.read_text(encoding="utf-8")
    held = dict(line.split("=", 1) for line in text.splitlines() if "=" in line and not line.startswith("#"))
    missing = [name for name in ADDED if not held.get(name, "").strip()]
    if missing:
        break_first = "" if text.endswith("\n") or not text else "\n"
        lines = "".join(f"{name}={secrets.token_urlsafe(32)}\n" for name in missing)
        with target.open("a", encoding="utf-8", newline="\n") as out:
            out.write(break_first + lines)
    return missing


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--add-missing", action="store_true")
    root = Path(__file__).parents[1]
    if parser.parse_args().add_missing:
        print("added:", ", ".join(add_missing(root / ".env")) or "nothing")
        raise SystemExit
    try:
        create(root / ".env.example", root / ".env")
        print("wrote .env")
    except FileExistsError:
        print(".env already exists, left unchanged")
