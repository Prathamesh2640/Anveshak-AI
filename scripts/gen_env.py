"""Writes .env from .env.example and generates every secret. Refuses to overwrite an existing .env.

`--add-missing` appends the secrets a newer version needs to an existing .env and touches no other line.
`--prod DIR` writes one env file for each production service (SEC-A12) into a new directory, with fresh
secrets and the outside keys copied from .env. It needs only the standard library (`python3 -I`).
"""

import argparse
import base64
import os
import re
import secrets
from pathlib import Path

PASSWORDS = (
    "PG_SUPERUSER_PASSWORD",
    "ANV_OWNER_PASSWORD",
    "ANV_APP_PASSWORD",
    "ANV_PUB_RO_PASSWORD",
    "ANV_MAINT_PASSWORD",
    "ANV_MONITOR_PASSWORD",
)
# for address hashing and cache keys, the prompt canaries, the admin listener, Grafana's admin login, and the
# origin check
ADDED = ("IP_HASH_SECRET", "CANARY_TOKEN_SEED", "ADMIN_TOKEN", "GRAFANA_ADMIN_PASSWORD", "ORIGIN_AUTH_SECRET")


# --prod: which file gets which name. Nothing else is written.
_STORES = "DB_HOST ANV_APP_PASSWORD REDIS_STATE_HOST REDIS_CACHE_HOST REDIS_CACHE_PORT REDIS_PASSWORD"
_CARD_KEYS = "GEMINI_API_KEY OPENROUTER_API_KEY GROQ_API_KEY"  # the providers of the tier that writes cards
PROD_FILES = {
    "api.env": f"ENV {_STORES} {_CARD_KEYS} TAVILY_API_KEY EXA_API_KEY CF_ACCOUNT_ID CF_AI_TOKEN "
    "PUBLIC_BASE_URL FETCH_USER_AGENT TURNSTILE_SECRET JWT_PRIVATE_KEY_B64 JWT_KID IP_HASH_SECRET "
    "CANARY_TOKEN_SEED ORIGIN_AUTH_SECRET ENFORCE_ORIGIN_AUTH",
    "worker.env": f"ENV {_STORES} {_CARD_KEYS} CANARY_TOKEN_SEED FETCH_USER_AGENT WORKER_METRICS_BIND",
    "admin.env": "DB_HOST ANV_MAINT_PASSWORD REDIS_STATE_HOST REDIS_PASSWORD ADMIN_TOKEN ADMIN_BIND",
    "migrate.env": "DB_HOST ANV_OWNER_PASSWORD",
    "postgres.env": "POSTGRES_PASSWORD POSTGRES_DB ANV_OWNER_PASSWORD ANV_APP_PASSWORD ANV_PUB_RO_PASSWORD "
    "ANV_MAINT_PASSWORD ANV_MONITOR_PASSWORD",
    "redis.env": "REDIS_PASSWORD",
    "caddy.env": "ORIGIN_AUTH_SECRET",
    "grafana.env": "GF_SECURITY_ADMIN_PASSWORD",
    "postgres-exporter.env": "DATA_SOURCE_NAME",
    "obs.env": "TELEGRAM_BOT_TOKEN TELEGRAM_CHAT_ID",
    "backup.env": "BACKUP_AGE_PUBLIC_KEY BACKUP_RCLONE_REMOTE",
}
_PROD_SECRETS = (
    "POSTGRES_PASSWORD",
    *PASSWORDS[1:],
    "REDIS_PASSWORD",
    "IP_HASH_SECRET",
    "CANARY_TOKEN_SEED",
    "ADMIN_TOKEN",
    "ORIGIN_AUTH_SECRET",
    "GF_SECURITY_ADMIN_PASSWORD",
)
_PROD_FIXED = {
    "ENV": "prod",
    "DB_HOST": "postgres",
    "POSTGRES_DB": "anveshak",
    "REDIS_STATE_HOST": "redis-state",
    "REDIS_CACHE_HOST": "redis-cache",
    "REDIS_CACHE_PORT": "6379",  # the code's default is the dev host's 6380
    "ENFORCE_ORIGIN_AUTH": "true",
    "WORKER_METRICS_BIND": "0.0.0.0",  # Prometheus is another container
    "ADMIN_BIND": "172.31.1.10",
    "BACKUP_AGE_PUBLIC_KEY": "",  # setup.sh asks for it; the private key never comes to the server
    "BACKUP_RCLONE_REMOTE": "gdrive:anveshak-backups",
}
# outside keys, copied from .env
_COPIED = (
    *_CARD_KEYS.split(),
    "TAVILY_API_KEY",
    "EXA_API_KEY",
    "CF_ACCOUNT_ID",
    "CF_AI_TOKEN",
    "TURNSTILE_SECRET",
    "TELEGRAM_BOT_TOKEN",
    "TELEGRAM_CHAT_ID",
)


def _signing_key() -> str:
    """An Ed25519 private key without a library: a fixed DER header and 32 random bytes (RFC 8410)."""
    der = bytes.fromhex("302e020100300506032b657004220420") + secrets.token_bytes(32)
    pem = f"-----BEGIN PRIVATE KEY-----\n{base64.b64encode(der).decode()}\n-----END PRIVATE KEY-----\n"
    return base64.b64encode(pem.encode()).decode()


def _read_env(path: Path) -> dict[str, str]:
    """The forms a hand-edited .env takes: NAME=value, quotes, `export`, and a ` #` note after a value."""
    found: dict[str, str] = {}
    lines = path.read_text(encoding="utf-8-sig").splitlines() if path.is_file() else []
    for line in lines:
        if match := re.match(r"\s*(?:export\s+)?([A-Za-z_]\w*)\s*=\s*(.*)", line):
            name, value = match.groups()
            quoted = re.match(r"""(["'])(.*?)\1\s*(?:#.*)?$""", value)
            found[name] = quoted[2] if quoted else re.split(r"(?:^|\s)#", value)[0].strip()
    return found


def create_prod(source: Path, target: Path) -> dict[str, str]:
    """Write every file of PROD_FILES into a new directory and return the values, which are secret."""
    env = _read_env(source)
    public = env.get("PUBLIC_BASE_URL", "")
    outside = {name: env.get(name, "") for name in _COPIED}
    outside["PUBLIC_BASE_URL"] = public if public.startswith("https://") else "https://anveshak-ai.pages.dev"
    outside["FETCH_USER_AGENT"] = env.get("FETCH_USER_AGENT") or "AnveshakBot/0.1"
    for name, value in outside.items():
        if set(value) & set("$'\"\\#"):  # compose or systemd would read it as something else
            raise SystemExit(f"{name} in .env holds one of $ ' \" \\ #; nothing was written")

    values = outside | _PROD_FIXED | {name: secrets.token_hex(32) for name in _PROD_SECRETS}
    values["JWT_KID"] = secrets.token_hex(8)
    values["JWT_PRIVATE_KEY_B64"] = _signing_key()
    values["DATA_SOURCE_NAME"] = (
        f"postgresql://anv_monitor:{values['ANV_MONITOR_PASSWORD']}@postgres:5432/anveshak?sslmode=disable"
    )

    try:
        target.mkdir(mode=0o700)
    except FileExistsError:
        raise SystemExit(f"{target} exists; nothing was changed") from None
    for file, names in PROD_FILES.items():
        handle = os.open(target / file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as out:
            out.write("".join(f"{name}={values[name]}\n" for name in names.split()))
    return values


def _secrets() -> dict[str, str]:
    # imported here so that --prod runs on a server with no packages installed
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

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
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--add-missing", action="store_true")
    modes.add_argument("--prod", type=Path, metavar="DIR")
    args = parser.parse_args()
    root = Path(__file__).parents[1]
    if args.prod:
        values = create_prod(root / ".env", args.prod)
        print("wrote", ", ".join(PROD_FILES), "to", args.prod)  # names only, never a value
        if empty := [name for name in _COPIED if not values[name]]:
            print("empty, fill in by hand:", ", ".join(empty))
        if values["TURNSTILE_SECRET"].startswith("1x000"):
            print("TURNSTILE_SECRET is Cloudflare's test secret and the API will not start with it")
        print("backup.env still needs BACKUP_AGE_PUBLIC_KEY (the public key only)")
        raise SystemExit
    if args.add_missing:
        print("added:", ", ".join(add_missing(root / ".env")) or "nothing")
        raise SystemExit
    try:
        create(root / ".env.example", root / ".env")
        print("wrote .env")
    except FileExistsError:
        print(".env already exists, left unchanged")
