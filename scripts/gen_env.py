"""Writes .env from .env.example and generates every secret. Refuses to overwrite an existing .env."""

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


def _secrets() -> dict[str, str]:
    key = Ed25519PrivateKey.generate()
    private = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    public = key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return {
        **{name: secrets.token_urlsafe(32) for name in PASSWORDS},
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


if __name__ == "__main__":
    root = Path(__file__).parents[1]
    try:
        create(root / ".env.example", root / ".env")
        print("wrote .env")
    except FileExistsError:
        print(".env already exists, left unchanged")
