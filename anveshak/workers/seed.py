"""Queue what config/seeds lists: `uv run python -m anveshak.workers.seed [--kind page] [--check] [--yes]`."""

import argparse
import asyncio
import hashlib
import re
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from itertools import groupby
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from arq import create_pool

from anveshak.core.cards.card import BATCH
from anveshak.core.cards.feeds import parse_feed
from anveshak.core.common.config import Settings
from anveshak.core.common.redis import connect
from anveshak.core.guard.fetch import Fetcher, FetchRefused, Polite
from anveshak.core.guard.sanitize import extract
from anveshak.core.retrieval.search import usable_url
from anveshak.workers.ingest import _HTML, Kind
from anveshak.workers.main import ROOT, redis_settings

SEEDS = ROOT / "config" / "seeds"
Listed = Kind | Literal["page"]
LISTS: dict[Listed, str] = {
    "blog": "blogs.txt",
    "youtube": "youtube.txt",
    "podcast": "podcasts.txt",
    "page": "pages.txt",
}
_CHANNEL = "https://www.youtube.com/feeds/videos.xml?channel_id="
_CALLS_PER_FEED = 4  # twenty entries, five to a call


class Refused(Exception):
    """The command does nothing, and says why."""


def read_list(folder: Path, kind: Listed) -> list[str]:
    """Addresses, one a line. YouTube lines are channel ids."""
    name = LISTS[kind]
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
            raise Refused(f"{name} line {number}: not an address")
        feeds.append(entry)
    return list(dict.fromkeys(feeds))


async def seed(
    folder: Path,
    kinds: list[Listed],
    queue: Any,
    ask: Callable[[str], str] = input,
    say: Callable[[str], None] = print,
) -> None:
    feeds = [(url, kind) for kind in kinds if kind != "page" for url in read_list(folder, kind)]
    pages = read_list(folder, "page") if "page" in kinds else []
    # one site to a job: pages of one site share a model call, pages of two sites never do
    batches = []
    for _, site in groupby(sorted(pages, key=_site), key=_site):
        same = list(site)
        batches += [same[start : start + BATCH] for start in range(0, len(same), BATCH)]
    if feeds:
        say(f"{len(feeds)} feeds, at most {_CALLS_PER_FEED * len(feeds)} model calls")
    if pages:
        say(f"{len(pages)} pages, at most {len(batches)} model calls")
    if ask("Type yes to queue them: ") != "yes":
        raise Refused("nothing queued: the answer was not yes")
    today = datetime.now(UTC).date().isoformat()

    async def put(name: str, key: str, *args: Any) -> bool:
        job_id = f"{name}:{hashlib.sha1(key.encode(), usedforsecurity=False).hexdigest()}:{today}"
        return await queue.enqueue_job(name, *args, _job_id=job_id) is not None

    queued = 0
    for url, kind in feeds:
        queued += await put("ingest_feed", url, url, kind)
    for batch in batches:
        queued += await put("ingest_pages", " ".join(batch), batch)
    say(f"queued {queued} jobs")


def _site(url: str) -> str:
    return urlsplit(url).hostname or ""


async def check(
    folder: Path, kinds: list[Listed], polite: Polite, say: Callable[[str], None] = print
) -> None:
    """Fetch each address once and say what came of it. Stores nothing."""
    listed = [(url, each) for each in kinds for url in read_list(folder, each)]
    for url, kind in listed:
        try:
            if kind == "page":
                seen = extract((await polite.get(url, accept=_HTML)).text)
                say(f"ok, {len(seen.text.split())} words {url}")
                continue
            entries = parse_feed((await polite.get(url)).text)
        except FetchRefused as refusal:
            say(f"refused ({refusal.reason}{f' {refusal.status}' if refusal.status else ''}) {url}")
        except ValueError:
            say(f"not a feed {url}")
        else:
            say(f"ok, {len(entries)} entries {url}")


async def _main(arguments: argparse.Namespace) -> int:
    kinds: list[Listed] = list(LISTS) if arguments.kind == "all" else [arguments.kind]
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
    parser.add_argument("--kind", choices=[*LISTS, "all"], default="all")
    parser.add_argument("--check", action="store_true", help="fetch each address once; store nothing")
    parser.add_argument("--yes", action="store_true", help="do not ask before queueing")
    return asyncio.run(_main(parser.parse_args()))


if __name__ == "__main__":
    sys.exit(main())
