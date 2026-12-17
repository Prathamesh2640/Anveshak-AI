"""`anv-admin`: the operator's side of the admin listener. Prints the answer as JSON.

Exit 0 on success, 1 when the listener refused or did not answer, 2 for a missing token or bad arguments (and then
nothing is sent). The token is read from ADMIN_TOKEN (the environment, then `.env`) and goes in one header only.
"""

import argparse
import json
import sys
from collections.abc import Sequence
from typing import Any, get_args
from urllib.parse import quote

import httpx
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from anveshak.admin.app import SUBJECT, Flag


class _Env(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)
    admin_token: SecretStr = SecretStr("")
    admin_url: str = "http://127.0.0.1:8081"


def _subject(value: str) -> str:
    if not SUBJECT.fullmatch(value):
        raise argparse.ArgumentTypeError("a subject is p:<session id> or ip:<32 hex>")
    return value


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="anv-admin", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    flags = commands.add_parser("flags", help="the kill switches").add_subparsers(
        dest="action", required=True
    )
    flags.add_parser("get")
    switch = flags.add_parser("set")
    switch.add_argument("name", choices=get_args(Flag))
    switch.add_argument("value", choices=["true", "false"])
    ban = commands.add_parser("ban", help="ban a session or an address")
    ban.add_argument("subject", type=_subject)
    ban.add_argument("--hours", type=int, default=1)
    ban.add_argument("--reason", default="")
    commands.add_parser("unban").add_argument("subject", type=_subject)
    commands.add_parser("events").add_argument("--hours", type=int, default=24)
    tombstone = commands.add_parser("tombstone", help="take a page down for good")
    tombstone.add_argument("url")
    tombstone.add_argument("--reason", default="")
    commands.add_parser("purge", help="delete expired data now")
    return parser


def _request(args: argparse.Namespace) -> tuple[str, str, dict[str, Any]]:
    """Method, path and the keyword arguments for httpx."""
    match args.command:
        case "flags" if args.action == "get":
            return "GET", "/admin/flags", {}
        case "flags":
            return "PUT", f"/admin/flags/{args.name}", {"json": {"value": args.value == "true"}}
        case "ban":
            body = {"subject": args.subject, "hours": args.hours, "reason": args.reason}
            return "POST", "/admin/bans", {"json": body}
        case "unban":
            return "DELETE", f"/admin/bans/{quote(args.subject, safe=':')}", {}
        case "events":
            return "GET", "/admin/events", {"params": {"hours": args.hours}}
        case "tombstone":
            return "POST", "/admin/tombstones", {"json": {"url": args.url, "reason": args.reason}}
        case _:
            return "POST", "/admin/purge", {}


def main(
    argv: Sequence[str] | None = None,
    *,
    transport: httpx.BaseTransport | None = None,
    env_file: str | None = ".env",
) -> int:
    args = _parser().parse_args(argv)
    env = _Env(_env_file=env_file)
    token = env.admin_token.get_secret_value()
    if not token:
        print("ADMIN_TOKEN is not set (environment or .env).", file=sys.stderr)
        return 2
    method, path, options = _request(args)

    def say(text: str) -> str:
        return text.replace(token, "***")

    # no proxy from the environment and no redirect: the token goes to the one address named, and nowhere else
    with httpx.Client(
        base_url=env.admin_url,
        headers={"X-Admin-Token": token},
        timeout=httpx.Timeout(300, connect=5),  # a purge answers when it is done
        follow_redirects=False,
        trust_env=False,
        transport=transport,
    ) as client:
        try:
            response = client.request(method, path, **options)
        except httpx.HTTPError as error:
            print(f"Cannot reach the admin listener: {say(type(error).__name__)}", file=sys.stderr)
            return 1
    try:
        body = response.json()
    except ValueError:
        body = None
    if response.is_success:
        print(json.dumps(body, indent=2))
        return 0
    detail = body.get("error", {}) if isinstance(body, dict) else {}
    print(
        say(f"{response.status_code} {detail.get('code', '')}: {detail.get('message', '')}"), file=sys.stderr
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
