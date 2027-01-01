"""The only way a page is fetched. It reaches public addresses only, however the address is written.

Each hop is resolved once, every address it names must be public, and the connection goes to the checked address
while the certificate is still verified against the name: a second, different DNS answer cannot redirect it.
"""

import asyncio
import codecs
import hashlib
import ipaddress
import socket
import ssl
import zlib
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from typing import Any, Literal, cast
from urllib.parse import urljoin

import httpcore
import httpx
from redis.asyncio import Redis
from redis.exceptions import RedisError

from anveshak.core.guard import robots
from anveshak.core.retrieval.search import usable_url

Reason = Literal[
    "scheme", "port", "host", "address", "redirects", "too_large", "type", "status", "timeout", "robots"
]
Resolve = Callable[[str, int], Awaitable[list[str]]]
Before = Callable[[str], Awaitable[None]]
PAGE_TYPES = frozenset(
    {
        "text/html",
        "application/xhtml+xml",
        "application/rss+xml",
        "application/atom+xml",
        "application/xml",
        "text/xml",
        "text/plain",
    }
)
MAX_BYTES = 2_000_000
_REDIRECTS = 3
_ROBOTS_BYTES = 500_000
_ROBOTS_TTL_S = 86_400
_FAILED_ROBOTS_TTL_S = 3_600  # a site that is briefly broken is asked again soon
_SLOT_WAIT_S = 5.0
_ROBOTS_WAIT_S = 3.0  # shorter than a whole fetch, so a stalling file is remembered as a no
# decoding takes linear time for these; some others (punycode) take quadratic time, on the event loop
_CHARSETS = frozenset(
    ["utf-8", "utf-16", "utf-16-le", "utf-16-be", "ascii", "cp932", "shift_jis", "euc_jp", "gbk", "gb2312"]
    + ["gb18030", "big5", "euc_kr", "koi8-r", "tis-620", "cp874"]
)
_GLOBAL_V6 = ipaddress.IPv6Network("2000::/3")


class FetchRefused(Exception):
    def __init__(self, reason: Reason, status: int | None = None) -> None:
        super().__init__(f"fetch refused: {reason}")
        self.reason, self.status = reason, status


@dataclass(frozen=True)
class Page:
    url: str  # after redirects
    content_type: str
    text: str


def public_address(ip: str) -> bool:
    try:
        address = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped:
            return public_address(str(address.ipv4_mapped))
        # outside the global range sit loopback, link-local, the old IPv4-compatible form and NAT64
        if address.scope_id or address not in _GLOBAL_V6:
            return False
        for inner in (address.sixtofour, address.teredo and address.teredo[1]):
            if inner:
                return public_address(str(inner))
    return address.is_global and not address.is_multicast


async def system_resolve(host: str, port: int) -> list[str]:
    found = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(str(entry[4][0]) for entry in found))


class _Pinned(httpcore.AsyncNetworkBackend):
    """Connects to the address that was checked, whatever the name says by now."""

    def __init__(self, inner: httpcore.AsyncNetworkBackend, address: str) -> None:
        self.inner, self.address = inner, address

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        return await self.inner.connect_tcp(
            self.address, port, timeout=timeout, local_address=local_address, socket_options=socket_options
        )

    async def sleep(self, seconds: float) -> None:
        await self.inner.sleep(seconds)


def _target(url: str) -> httpx.URL:
    try:
        parsed = httpx.URL(url)
    except (httpx.InvalidURL, ValueError) as error:
        raise FetchRefused("host") from error
    if parsed.scheme not in ("http", "https"):
        raise FetchRefused("scheme")
    if not parsed.host or ".." in parsed.host or parsed.userinfo:
        raise FetchRefused("host")
    if parsed.port not in (None, 80, 443):
        raise FetchRefused("port")
    if not usable_url(url):  # the address goes into a card: no spaces, control characters or overlong ones
        raise FetchRefused("host")
    return parsed


def _decode(body: bytes, header: str) -> str:
    charset = "utf-8"
    for part in header.split(";")[1:]:
        name, _, value = part.strip().partition("=")
        if name.lower() == "charset" and value:
            charset = value.strip("\"' ")
    try:
        known = codecs.lookup(charset).name
        if not (known in _CHARSETS or known.startswith(("iso8859", "cp125"))):
            charset = "utf-8"
        return body.decode(charset, "replace")
    except (LookupError, ValueError):
        return body.decode("utf-8", "replace")


class Fetcher:
    def __init__(
        self,
        user_agent: str,
        resolve: Resolve = system_resolve,
        backend: httpcore.AsyncNetworkBackend | None = None,
        connect_s: float = 2.0,
        total_s: float = 6.0,
    ) -> None:
        self.user_agent, self.resolve = user_agent, resolve
        self.backend = backend or httpcore.AnyIOBackend()
        self.connect_s, self.total_s = connect_s, total_s
        self.tls = ssl.create_default_context()  # once: it reads every trusted certificate

    async def get(
        self,
        url: str,
        *,
        accept: frozenset[str] = PAGE_TYPES,
        max_bytes: int = MAX_BYTES,
        before: Before | None = None,
    ) -> Page:
        """`before` is asked about every address, redirects included, before it is connected to."""
        try:
            async with asyncio.timeout(self.total_s):
                for _ in range(_REDIRECTS + 1):
                    target = _target(url)
                    if before:
                        await before(url)
                    page, location = await self._hop(target, url, accept, max_bytes)
                    if page:
                        return page
                    url = urljoin(url, location)
                raise FetchRefused("redirects")
        except (TimeoutError, httpcore.TimeoutException) as error:
            raise FetchRefused("timeout") from error
        except (httpcore.NetworkError, httpcore.ProtocolError, OSError) as error:
            raise FetchRefused("host") from error
        except (ValueError, httpx.InvalidURL) as error:  # a name or a Location nothing can parse
            raise FetchRefused("host") from error

    async def _hop(
        self, target: httpx.URL, url: str, accept: frozenset[str], max_bytes: int
    ) -> tuple[Page | None, str]:
        port = target.port or (443 if target.scheme == "https" else 80)
        try:  # the same spelling that is sent: the system would turn a Unicode name into another one
            addresses = await self.resolve(target.raw_host.decode("ascii"), port)
        except OSError as error:
            raise FetchRefused("host") from error
        if not addresses or not all(public_address(address) for address in addresses):
            raise FetchRefused("address")

        request_url = httpcore.URL(
            scheme=target.raw_scheme, host=target.raw_host, port=target.port, target=target.raw_path
        )
        headers = [
            (b"Host", target.netloc),
            (b"User-Agent", self.user_agent.encode("ascii", "replace")),
            (b"Accept-Encoding", b"gzip, identity"),
        ]
        timeouts = dict.fromkeys(("connect", "read", "write", "pool"), self.total_s) | {
            "connect": self.connect_s
        }
        # a pool per hop: nothing is kept between hops, so no connection or cookie carries over
        async with (
            httpcore.AsyncConnectionPool(
                ssl_context=self.tls,
                network_backend=_Pinned(self.backend, addresses[0]),
            ) as pool,
            pool.stream("GET", request_url, headers=headers, extensions={"timeout": timeouts}) as response,
        ):
            fields = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in response.headers}
            if response.status in (301, 302, 303, 307, 308) and fields.get("location"):
                return None, fields["location"]
            if response.status != 200:
                raise FetchRefused("status", response.status)
            kind = fields.get("content-type", "").split(";")[0].strip().lower()
            encoding = fields.get("content-encoding", "identity").strip().lower()
            if kind not in accept or encoding not in ("identity", "gzip", ""):
                raise FetchRefused("type")
            body = await self._body(response, encoding == "gzip", max_bytes)
        return Page(url, kind, _decode(body, fields.get("content-type", ""))), ""

    async def _body(self, response: httpcore.Response, gzipped: bool, max_bytes: int) -> bytes:
        inflate = zlib.decompressobj(16 + zlib.MAX_WBITS) if gzipped else None
        body, received = bytearray(), 0
        async for part in response.aiter_stream():
            received += len(part)
            if inflate:  # asked for no more than would break the cap, so a bomb is never unpacked
                try:
                    part = inflate.decompress(part, max_bytes - len(body) + 1)
                except zlib.error as error:
                    raise FetchRefused("type") from error
            body += part
            if received > max_bytes or len(body) > max_bytes:
                raise FetchRefused("too_large")
            if inflate and inflate.eof:  # what follows the end of the stream is not part of the page
                break
        return bytes(body)


class _NoSlotError(Exception):
    """Our own pace could not be kept, which says nothing about the site."""


class Polite:
    """Every page goes through here: the site's robots.txt first, then its one-second slot.

    Both are asked for every address dialled, so a redirect cannot lead past either.
    """

    def __init__(
        self,
        fetcher: Fetcher,
        cache: Redis | None,
        state: Redis,
        agent: str = "AnveshakBot",
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.fetcher, self.cache, self.state = fetcher, cache, state
        self.agent, self.sleep = agent, sleep

    async def get(self, url: str, **kwargs: Any) -> Page:
        return await self.fetcher.get(url, before=self._allow, **kwargs)

    async def _allow(self, url: str) -> None:
        parsed = httpx.URL(url)
        netloc = parsed.netloc.decode("ascii").replace(".:", ":").rstrip(".")
        rules = await self._robots(f"{parsed.scheme}://{netloc}")
        if not robots.allowed(rules, self.agent, parsed.raw_path.decode("ascii")):
            raise FetchRefused("robots")
        await self._slot(url)

    async def _robots(self, origin: str) -> str:
        key = "robots:" + hashlib.sha256(origin.encode()).hexdigest()
        if self.cache is not None:
            try:
                if (kept := await self.cache.get(key)) is not None:
                    return str(kept)
            except RedisError:
                pass  # read it again
        ttl = _ROBOTS_TTL_S
        await self._slot(origin)  # outside the try: a pace we cannot keep is not the site saying no
        loop = asyncio.get_running_loop()
        hops: list[str] = []
        queued = 0.0

        async def paced(url: str) -> None:  # the first hop's slot is taken above; a redirect takes its own
            nonlocal queued
            if hops:
                started, end = loop.time(), cast(float, deadline.when())
                deadline.reschedule(None)  # waiting our turn is not the site being slow
                try:
                    await self._slot(url)
                except FetchRefused as refusal:
                    raise _NoSlotError from refusal
                finally:  # counted even when the fetcher's own time runs out while we wait
                    queued += loop.time() - started
                deadline.reschedule(end + loop.time() - started)
            hops.append(url)

        try:
            async with asyncio.timeout(_ROBOTS_WAIT_S) as deadline:
                page = await self.fetcher.get(
                    f"{origin}/robots.txt",
                    accept=frozenset({"text/plain"}),
                    max_bytes=_ROBOTS_BYTES,
                    before=paced,
                )
            text = page.text
        except _NoSlotError as error:
            raise FetchRefused("timeout") from error
        except TimeoutError:
            text, ttl = "User-agent: *\nDisallow: /", _FAILED_ROBOTS_TTL_S
        except FetchRefused as refusal:
            # after this long in our own queue, the fetcher's time ran out because of us
            if refusal.reason == "timeout" and queued >= _ROBOTS_WAIT_S:
                raise
            if refusal.status in (404, 410):  # no file: nothing is forbidden
                text = ""
            else:  # refused, broken or unreadable: assume the site says no
                text, ttl = "User-agent: *\nDisallow: /", _FAILED_ROBOTS_TTL_S
        if self.cache is not None:
            try:
                await self.cache.set(key, text, ex=ttl)
            except RedisError:
                pass
        return text

    async def _slot(self, url: str) -> None:
        key = f"polite:{httpx.URL(url).host.rstrip('.')}"
        waited = 0.0
        try:
            while not await self.state.set(key, 1, nx=True, px=1000):
                if waited >= _SLOT_WAIT_S:
                    raise FetchRefused("timeout")
                left = max(await self.state.pttl(key), 0) / 1000 + 0.01
                await self.sleep(left)
                waited += left
        except RedisError as error:  # without the store the pace cannot be kept, so nothing is fetched
            raise FetchRefused("timeout") from error
