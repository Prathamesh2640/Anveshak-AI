"""robots.txt and the one-second slot, against the real cache and state Redis."""

import asyncio
import hashlib
import time
from uuid import uuid4

import pytest
from pydantic import SecretStr

from anveshak.core.common.redis import connect as redis_connect
from anveshak.core.guard import robots as rules
from anveshak.core.guard.fetch import FetchRefused, Page, Polite
from tests.integration.conftest import ENV


def redis(kind):
    return redis_connect(
        ENV[f"REDIS_{kind}_HOST"], int(ENV[f"REDIS_{kind}_PORT"]), SecretStr(ENV.get("REDIS_PASSWORD", ""))
    )


@pytest.fixture
async def stores():
    cache, state = redis("CACHE"), redis("STATE")
    yield cache, state
    await cache.aclose()
    await state.aclose()


class Web:
    """Stands in for the fetcher: robots.txt answers as told, every other page is fine."""

    def __init__(self, robots="User-agent: *\nDisallow: /private\n", status=200):
        self.robots, self.status = robots, status
        self.asked: list[tuple[str, float]] = []
        self.redirect = ""

    async def get(self, url, *, before=None, **kwargs):
        if before:
            await before(url)
            if self.redirect and not url.endswith("/robots.txt"):
                url = self.redirect
                await before(url)
        self.asked.append((url, time.monotonic()))
        if url.endswith("/robots.txt"):
            if self.status != 200:
                raise FetchRefused("status", self.status)
            return Page(url, "text/plain", self.robots)
        return Page(url, "text/html", "page")


def host():
    return f"https://{uuid4().hex}.example"  # no earlier run can have cached it


async def test_a_path_the_site_forbids_is_never_asked_for(stores):
    web, site = Web(), host()

    with pytest.raises(FetchRefused, match="robots"):
        await Polite(web, *stores).get(f"{site}/private/x")

    assert [url for url, _ in web.asked] == [f"{site}/robots.txt"]


async def test_the_rules_are_read_once_and_every_request_waits_for_the_slot(stores):
    # Nothing is timed: Redis expires keys by the wall clock, which can step on a CI machine.
    web, site, state, waits = Web(), host(), stores[1], []
    key, get = f"polite:{site.removeprefix('https://')}", web.get

    async def give_up(seconds):
        waits.append(seconds)
        await state.delete(key)

    async def holding(url, **kwargs):  # the slot stays taken for a minute after every request
        page = await get(url, **kwargs)
        await state.set(key, 1, px=60_000)
        return page

    web.get = holding
    polite = Polite(web, *stores, sleep=give_up)
    await polite.get(f"{site}/a")
    await polite.get(f"{site}/b")

    assert [url for url, _ in web.asked] == [f"{site}/robots.txt", f"{site}/a", f"{site}/b"]
    assert len(waits) == 2  # robots.txt found the slot free; /a and /b found it taken


@pytest.mark.parametrize("status, allowed", [(404, True), (410, True), (403, False), (500, False)])
async def test_what_a_missing_or_refused_robots_file_means(stores, status, allowed):
    web, url = Web(status=status), f"{host()}/a"

    if allowed:
        assert (await Polite(web, *stores).get(url)).text == "page"
    else:
        with pytest.raises(FetchRefused, match="robots"):
            await Polite(web, *stores).get(url)


async def test_a_redirect_is_held_to_the_rules_of_where_it_lands(stores):
    web, site, other = Web(), host(), host()
    web.redirect = f"{other}/private/y"

    with pytest.raises(FetchRefused, match="robots"):
        await Polite(web, *stores).get(f"{site}/a")


async def test_the_rules_are_still_obeyed_without_the_cache(stores, dead_port):
    down = redis_connect("127.0.0.1", dead_port, SecretStr(""))

    with pytest.raises(FetchRefused, match="robots"):
        await Polite(Web(), down, stores[1]).get(f"{host()}/private/x")
    await down.aclose()


async def test_nothing_is_fetched_when_the_pace_cannot_be_kept(stores, dead_port):
    down, web = redis_connect("127.0.0.1", dead_port, SecretStr("")), Web()

    with pytest.raises(FetchRefused, match="timeout"):
        await Polite(web, stores[0], down).get(f"{host()}/a")
    await down.aclose()
    assert web.asked == []


async def test_every_key_it_writes_expires(stores):
    cache, state = stores
    site = host()
    before = set(await cache.keys("robots:*"))

    await Polite(Web(), cache, state).get(f"{site}/a")

    (key,) = set(await cache.keys("robots:*")) - before
    assert 0 < await cache.ttl(key) <= 86_400
    assert 0 < await state.pttl(f"polite:{site.removeprefix('https://')}") <= 1000


@pytest.mark.parametrize(
    "robots, path, allowed",
    [
        ("\ufeffUser-agent: *\nDisallow: /\n", "/a", False),
        ("User-agent: *\nAllow: /\nDisallow: /private\n", "/private/x", False),
        ("User-agent: *\nDisallow: /a\nAllow: /a/open\n", "/a/open/x", True),
        ("User-agent: *\nDisallow: /*.php$\n", "/x/y.php", False),
        ("User-agent: *\nDisallow: /*.php$\n", "/x/y.php5", True),
        ("User-agent: *\nDisallow: /*/draft*\n", "/b/drafts", False),
        ("User-agent: AnveshakBot\nDisallow:\n\nUser-agent: *\nDisallow: /\n", "/a", True),
        ("User-agent: *\nUser-agent: other\nDisallow: /a # note\n", "/a", False),
        ("User-agent: *\nDisallow: /a\n", "/b?x=/a", True),
    ],
)
async def test_the_rules_of_a_robots_file_are_read_as_sites_write_them(stores, robots, path, allowed):
    web, url = Web(robots=robots), f"{host()}{path}"

    if allowed:
        assert (await Polite(web, *stores).get(url)).text == "page"
    else:
        with pytest.raises(FetchRefused, match="robots"):
            await Polite(web, *stores).get(url)


async def test_a_redirected_robots_file_keeps_the_pace_of_where_it_goes(stores):
    other, held = host(), []
    cache, state = stores

    class Moved(Web):
        async def get(self, url, *, before=None, **kwargs):
            if url.endswith("/robots.txt") and not url.startswith(other):
                await before(url)
                await before(f"{other}/robots.txt")
                held.append(await state.exists(f"polite:{other.removeprefix('https://')}"))
                return Page(f"{other}/robots.txt", "text/plain", "")
            return await super().get(url, before=before, **kwargs)

    await Polite(Moved(), cache, state).get(f"{host()}/a")

    assert held == [1]


async def test_a_name_with_a_trailing_dot_shares_the_pace(stores):
    state, site, waits = stores[1], host(), []
    key = f"polite:{site.removeprefix('https://')}"

    async def give_up(seconds):
        waits.append(seconds)
        await state.delete(key)

    polite = Polite(Web(), *stores, sleep=give_up)
    await polite.get(f"{site}/a")
    await state.set(key, 1, px=60_000)
    waits.clear()

    await polite.get(f"{site}./b")

    assert len(waits) == 1


@pytest.mark.parametrize(
    "robots, allowed",
    [
        ("User-agent: bot\nAllow: /\n\nUser-agent: *\nDisallow: /\n", False),
        ("User-agent: AnveshakBot/1.0\nAllow: /\n\nUser-agent: *\nDisallow: /\n", True),
        ("User-agent: *\n" + "Allow: /x\n" * 2000 + "Disallow: /\n", False),
    ],
)
def test_only_our_own_group_applies_and_no_rule_is_silently_lost(robots, allowed):
    assert rules.allowed(robots, "AnveshakBot/0.1", "/a") is allowed


def test_a_robots_file_of_many_names_is_read_quickly():
    started = time.perf_counter()

    rules.allowed("user-agent:q\n" * 6000 + "allow:\n" * 12_000, "AnveshakBot/0.1", "/a")

    assert time.perf_counter() - started < 1


async def test_our_own_queue_is_not_remembered_as_the_site_saying_no(stores):
    cache, state = stores
    site, other = host(), host()
    busy = f"polite:{other.removeprefix('https://')}"

    class Moved(Web):
        async def get(self, url, *, before=None, **kwargs):
            if url == f"{site}/robots.txt":
                await before(url)
                await before(f"{other}/robots.txt")
                return Page(f"{other}/robots.txt", "text/plain", "")
            return await super().get(url, before=before, **kwargs)

    async def no_wait(seconds):
        pass

    polite = Polite(Moved(), cache, state, sleep=no_wait)
    await state.set(busy, 1, px=60_000)

    with pytest.raises(FetchRefused, match="timeout"):
        await polite.get(f"{site}/a")

    await state.delete(busy)
    assert (await Polite(Moved(), cache, state).get(f"{site}/a")).text == "page"


async def test_a_timeout_after_a_long_queue_is_not_remembered(stores):
    cache, state = stores
    site, other = host(), host()

    class Slow(Web):
        async def get(self, url, *, before=None, **kwargs):
            if url == f"{site}/robots.txt":
                await before(url)
                await before(f"{other}/robots.txt")
                raise FetchRefused("timeout")  # the fetcher's whole time, most of it spent queueing
            return await super().get(url, before=before, **kwargs)

    await state.set(f"polite:{other.removeprefix('https://')}", 1, px=3100)

    with pytest.raises(FetchRefused, match="timeout"):
        await Polite(Slow(), cache, state).get(f"{site}/a")

    assert await cache.get("robots:" + hashlib.sha256(site.encode()).hexdigest()) is None


async def test_a_fetcher_that_gives_up_while_we_queue_is_not_remembered(stores):
    cache, state = stores
    site, other = host(), host()

    class Impatient(Web):
        async def get(self, url, *, before=None, **kwargs):
            await before(url)
            try:
                async with asyncio.timeout(3.1):  # the fetcher's own time, run out while we wait
                    await before(f"{other}/robots.txt")
            except TimeoutError as error:
                raise FetchRefused("timeout") from error
            raise AssertionError("the slot was never free")

    await state.set(f"polite:{other.removeprefix('https://')}", 1, px=10_000)

    with pytest.raises(FetchRefused, match="timeout"):
        await Polite(Impatient(), cache, state).get(f"{site}/a")

    assert await cache.get("robots:" + hashlib.sha256(site.encode()).hexdigest()) is None
