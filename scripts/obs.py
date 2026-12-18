"""Writes Alertmanager's configuration from .env: `uv run python -m scripts.obs render`.

The bot token goes to a file of its own (mode 600) that the configuration only names. Without Telegram
settings the alerts are still evaluated and shown by Prometheus, and sent to nobody.
"""

import argparse
import os
import re
from pathlib import Path
from string import Template

from dotenv import dotenv_values

ROOT = Path(__file__).parents[1]
ALERTMANAGER = ROOT / "infra" / "alertmanager"

_TELEGRAM = """    telegram_configs:
      - bot_token_file: /etc/alertmanager/tg_token
        chat_id: {chat}
        send_resolved: true"""


def render(env_file: Path, out: Path) -> None:
    values = dotenv_values(env_file, interpolate=False)
    token, chat = values.get("TELEGRAM_BOT_TOKEN"), values.get("TELEGRAM_CHAT_ID")
    # these messages name the setting and never its value
    if bool(token) != bool(chat):
        raise SystemExit("set both TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID, or neither")
    if chat and not re.fullmatch(r"-?[1-9][0-9]*", chat):
        raise SystemExit("TELEGRAM_CHAT_ID must be the chat's number")

    out.mkdir(parents=True, exist_ok=True)
    secret = out / "tg_token"
    secret.unlink(missing_ok=True)  # an old token does not outlive its setting
    if token:
        with os.fdopen(os.open(secret, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as file:
            file.write(token)

    template = Template((ALERTMANAGER / "alertmanager.yml.tmpl").read_text(encoding="utf-8"))
    config = template.substitute(
        receiver="tg" if token else "drop",
        telegram=_TELEGRAM.format(chat=chat) if token else "",
    )
    (out / "alertmanager.yml").write_text(config, encoding="utf-8", newline="\n")
    print(f"alertmanager.yml written; alerts go to {'Telegram' if token else 'nobody'}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    parser.add_argument("command", choices=["render"])
    parser.add_argument("--env", type=Path, default=ROOT / ".env")
    parser.add_argument("--out", type=Path, default=ALERTMANAGER)
    args = parser.parse_args()
    render(args.env, args.out)


if __name__ == "__main__":
    main()
