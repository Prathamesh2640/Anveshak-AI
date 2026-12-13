"""Queue the feeds in config/seeds: `uv run python -m anveshak.workers.seed [--kind blog] [--check] [--yes]`."""

import argparse
import asyncio
import hashlib
import re
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from arq import create_pool

from anveshak.core.cards.feeds import parse_feed
from anveshak.core.common.config import Settings
from anveshak.core.common.redis import connect
from anveshak.core.guard.fetch import Fetcher, FetchRefused, Polite
from anveshak.core.retrieval.search import usable_url
from anveshak.workers.ingest import Kind
from anveshak.workers.main import ROOT, redis_settings

SEEDS = ROOT / "config" / "seeds"
FEEDS: dict[Kind, str] = {"blog": "blogs.txt", "youtube": "youtube.txt", "podcast": "podcasts.txt"}
_CHANNEL = "https://www.youtube.com/feeds/videos.xml?channel_id="
_CALLS_PER_FEED = 4  # twenty entries, five to a call


class Refused(Exception):
    """The command does nothing, and says why."""


def read_list(folder: Path, kind: Kind) -> list[str]:
    """Feed addresses, one a line. YouTube lines are channel ids."""
    name = FEEDS[kind]
    lines = (folder / name).read_text(encoding="utf-8").splitlines()
    if lines and lines[0].strip() == "# DRAFT":
        raise Refused(f"{name} is a draft: read it, delete what you do not want and its first line, # DRAFT")
    feeds = []
    for number, line in enumerate(lines, 1):
        entry = re.sub(r"(^|\s)#.*", "", line).strip()
        if not entry:
            continue
        if kind == "youtube" and re.fullmatch(r"UC[A-Za-z0-9_-]{4,40}", entry):
            entry = _CHANNEL + entry
        if not usable_url(entry) or " " in entry:
            raise Refused(f"{name} line {number}: not a feed address")
        feeds.append(entry)
    return list(dict.fromkeys(feeds))


async def seed(
    folder: Path,
    kinds: list[Kind],
    queue: Any,
    ask: Callable[[str], str] = input,
    say: Callable[[str], None] = print,
) -> None:
    feeds = [(url, kind) for kind in kinds for url in read_list(folder, kind)]
    say(f"{len(feeds)} feeds, at most {_CALLS_PER_FEED * len(feeds)} model calls")
    if ask("Type yes to queue them: ") != "yes":
        raise Refused("nothing queued: the answer was not yes")
    today = datetime.now(UTC).date().isoformat()
    queued = 0
    for url, kind in feeds:
        job_id = f"feed:{hashlib.sha1(url.encode(), usedforsecurity=False).hexdigest()}:{today}"
        queued += await queue.enqueue_job("ingest_feed", url, kind, _job_id=job_id) is not None
    say(f"queued {queued} feeds")


async def check(folder: Path, kinds: list[Kind], polite: Polite, say: Callable[[str], None] = print) -> None:
    """Fetch each feed once and say what came of it. Stores nothing."""
    for url, _ in [(url, kind) for kind in kinds for url in read_list(folder, kind)]:
        try:
            entries = parse_feed((await polite.get(url)).text)
        except FetchRefused as refusal:
            say(f"refused ({refusal.reason}{f' {refusal.status}' if refusal.status else ''}) {url}")
        except ValueError:
            say(f"not a feed {url}")
        else:
            say(f"ok, {len(entries)} entries {url}")


async def _main(arguments: argparse.Namespace) -> int:
    kinds: list[Kind] = list(FEEDS) if arguments.kind == "all" else [arguments.kind]
    settings = Settings()
    try:
        if arguments.check:
            state = connect(settings.redis_state_host, settings.redis_state_port, settings.redis_password)
            agent = settings.fetch_user_agent
            try:
                await check(SEEDS, kinds, Polite(Fetcher(agent), None, state, agent=agent))
            finally:
                await state.aclose()
        else:
            queue = await create_pool(redis_settings(settings))
            try:
                await seed(SEEDS, kinds, queue, ask=(lambda _: "yes") if arguments.yes else input)
            finally:
                await queue.aclose()
    except Refused as refused:
        print(refused)
        return 1
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kind", choices=[*FEEDS, "all"], default="all")
    parser.add_argument("--check", action="store_true", help="fetch each feed once; store nothing")
    parser.add_argument("--yes", action="store_true", help="do not ask before queueing")
    return asyncio.run(_main(parser.parse_args()))


if __name__ == "__main__":
    sys.exit(main())
