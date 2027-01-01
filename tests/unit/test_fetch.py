import asyncio
import gzip
import ssl
import time
import zlib

import httpcore
import pytest

from anveshak.core.guard.fetch import Fetcher, FetchRefused, public_address

AGENT = "AnveshakBot/test"
PUBLIC = "93.184.215.14"


def reply(body=b"<p>hello</p>", status=200, kind="text/html; charset=utf-8", **headers):
    fields = {"content-type": kind, "content-length": str(len(body))} | {
        k.replace("_", "-"): v for k, v in headers.items()
    }
    head = f"HTTP/1.1 {status} X\r\n" + "".join(f"{k}: {v}\r\n" for k, v in fields.items())
    return head.encode() + b"\r\n" + body


class Stream(httpcore.AsyncMockStream):
    def __init__(self, data, net):
        super().__init__([data])
        self.net = net

    async def write(self, buffer, timeout=None):
        self.net.sent.append(buffer)

    async def start_tls(self, ssl_context, server_hostname=None, timeout=None):
        self.net.names.append(server_hostname)
        self.net.contexts.append(ssl_context)
        return self


class Net(httpcore.AsyncNetworkBackend):
    """One canned answer per connection, and a note of where each one went."""

    def __init__(self, *replies):
        self.replies, self.dialled, self.sent, self.names = list(replies), [], [], []
        self.contexts = []

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        self.dialled.append((host, port))
        return Stream(self.replies.pop(0), self)

    async def sleep(self, seconds):
        await asyncio.sleep(seconds)


def resolver(table=None):
    asked = []

    async def resolve(host, port):
        asked.append(host)
        return (table or {}).get(host, [PUBLIC])

    resolve.asked = asked
    return resolve


def fetcher(net, resolve=None, **options):
    return Fetcher(AGENT, resolve or resolver(), net, **options)


async def refused(url, net, resolve=None, **options):
    with pytest.raises(FetchRefused) as caught:
        await fetcher(net, resolve, **options).get(url)
    return caught.value.reason


@pytest.mark.parametrize(
    "url, reason",
    [
        ("ftp://a.example/", "scheme"),
        ("file:///etc/passwd", "scheme"),
        ("http://u:p@a.example/", "host"),
        ("http://a.example:8080/", "port"),
        ("http:///path", "host"),
        ("not a url", "scheme"),
    ],
)
async def test_only_plain_web_addresses_are_tried(url, reason):
    resolve = resolver()

    assert await refused(url, Net(), resolve) == reason
    assert resolve.asked == []


@pytest.mark.parametrize(
    "address",
    ["127.0.0.1", "10.0.0.1", "172.16.0.1", "192.168.1.1", "169.254.169.254", "100.64.0.1", "0.0.0.0", "224.0.0.1",
     "::1", "::", "fe80::1", "fc00::1", "::ffff:127.0.0.1", "::127.0.0.1", "64:ff9b::7f00:1", "2002:7f00:1::1",
     "fe80::1%eth0", "not-an-address"],
)  # fmt: skip
async def test_a_name_that_leads_inside_is_never_dialled(address):
    net = Net()

    assert not public_address(address)
    assert await refused("http://a.example/", net, resolver({"a.example": [address]})) == "address"
    assert net.dialled == []


async def test_one_private_address_among_public_ones_refuses_the_name():
    net = Net()

    assert await refused("http://a.example/", net, resolver({"a.example": [PUBLIC, "10.0.0.1"]})) == "address"
    assert net.dialled == []


@pytest.mark.parametrize("target", ["http://127.0.0.1/", "http://inside.example/x", "ftp://a.example/"])
async def test_every_redirect_is_checked_again(target):
    net = Net(reply(status=302, location=target))
    resolve = resolver({"inside.example": ["10.0.0.5"], "127.0.0.1": ["127.0.0.1"]})

    with pytest.raises(FetchRefused):
        await fetcher(net, resolve).get("http://a.example/")
    assert len(net.dialled) == 1


async def test_at_most_three_redirects():
    hops = [reply(status=301, location="/next") for _ in range(4)]

    assert await refused("http://a.example/", Net(*hops)) == "redirects"


async def test_the_checked_address_is_dialled_and_the_name_is_still_verified():
    net = Net(reply(status=302, location="https://b.example/y"), reply(b"<p>there</p>"))
    resolve = resolver({"a.example": ["93.184.215.14"], "b.example": ["93.184.215.15"]})

    page = await fetcher(net, resolve).get("https://a.example/x")

    assert (page.url, page.text, page.content_type) == ("https://b.example/y", "<p>there</p>", "text/html")
    assert net.dialled == [("93.184.215.14", 443), ("93.184.215.15", 443)]
    assert net.names == ["a.example", "b.example"]
    assert resolve.asked == ["a.example", "b.example"]
    sent = b"".join(net.sent).decode()
    assert f"User-Agent: {AGENT}" in sent and "Host: a.example" in sent
    assert "cookie" not in sent.lower()


@pytest.mark.parametrize(
    "answer, reason",
    [
        (reply(b"x" * 2_000_001), "too_large"),
        (reply(gzip.compress(b"0" * 10_000_000), content_encoding="gzip"), "too_large"),
        (reply(b"x", content_encoding="br"), "type"),
        (reply(kind="image/png"), "type"),
        (reply(kind="application/pdf"), "type"),
        (reply(status=404), "status"),
    ],
)
async def test_what_we_will_not_read(answer, reason):
    assert await refused("http://a.example/", Net(answer)) == reason


async def test_gzip_and_the_named_charset_are_read():
    zipped = reply(gzip.compress("<p>नमस्ते</p>".encode()), content_encoding="gzip")
    latin = reply("<p>café</p>".encode("cp1252"), kind="text/html; charset=windows-1252")
    odd = reply(b"<p>ok</p>", kind="text/html; charset=rot13")

    assert (await fetcher(Net(zipped)).get("http://a.example/")).text == "<p>नमस्ते</p>"
    assert (await fetcher(Net(latin)).get("http://a.example/")).text == "<p>café</p>"
    assert (await fetcher(Net(odd)).get("http://a.example/")).text == "<p>ok</p>"


async def test_a_server_that_never_answers_is_given_up_on():
    class Silent(Net):
        async def connect_tcp(self, *args, **kwargs):
            await asyncio.sleep(10)

    assert await refused("http://a.example/", Silent(), total_s=0.2) == "timeout"


async def test_each_hop_is_offered_to_the_caller_before_it_is_dialled():
    net, seen = Net(reply(status=302, location="http://b.example/"), reply()), []

    async def before(url):
        seen.append((url, len(net.dialled)))

    await fetcher(net).get("http://a.example/", before=before)

    assert seen == [("http://a.example/", 0), ("http://b.example/", 1)]


async def test_a_charset_that_is_slow_to_decode_is_not_used():
    body = b"a" * 150_000 + b"-" + b"b" * 150_000
    started = time.perf_counter()

    page = await fetcher(Net(reply(body, kind="text/html; charset=punycode"))).get("http://a.example/")

    assert time.perf_counter() - started < 1 and len(page.text) == len(body)


@pytest.mark.parametrize(
    "target", ["http://[x", "//[", "http://xn--/", "http://xn--a.com/", "http://a..example/"]
)
async def test_a_hostile_redirect_is_a_refusal_not_a_crash(target):
    with pytest.raises(FetchRefused):
        await fetcher(Net(reply(status=302, location=target))).get("http://a.example/")


async def test_a_redirect_to_an_address_nobody_could_click_is_refused():
    net = Net(reply(status=302, location="/a b"), reply())

    assert await refused("http://a.example/", net) == "host"  # the address is stored and shown as it is


async def test_a_name_that_cannot_be_resolved_is_a_refusal():
    async def resolve(host, port):
        raise UnicodeError("label too long")

    assert await refused("http://a.example/", Net(), resolve) == "host"


async def test_the_name_resolved_is_the_name_sent():
    net, resolve = Net(reply()), resolver()

    await fetcher(net, resolve).get("http://faß.example/")

    assert resolve.asked == ["xn--fa-hia.example"]


async def test_a_bomb_is_never_unpacked_past_the_cap(monkeypatch):
    sizes: list[int] = []
    real = zlib.decompressobj

    class Watched:
        def __init__(self, *args):
            self.inner = real(*args)

        def decompress(self, data, limit=0):
            out = self.inner.decompress(data, limit)
            sizes.append(len(out))
            return out

    monkeypatch.setattr("anveshak.core.guard.fetch.zlib.decompressobj", Watched)
    bomb = reply(gzip.compress(b"0" * 10_000_000), content_encoding="gzip")

    assert await refused("http://a.example/", Net(bomb)) == "too_large"
    assert max(sizes) <= 2_000_001


async def test_nothing_is_read_after_the_end_of_a_compressed_page():
    read: list[bytes] = []

    class Response:
        async def aiter_stream(self):
            for part in (gzip.compress(b"ok"), b"junk", b"junk"):
                read.append(part)
                yield part

    assert await fetcher(Net())._body(Response(), True, 1000) == b"ok"  # type: ignore[arg-type]
    assert len(read) == 1


async def test_every_hop_shares_one_tls_context_that_checks_certificates():
    net = Net(reply(status=302, location="https://b.example/"), reply())

    await fetcher(net).get("https://a.example/")

    first, second = net.contexts
    assert first is second
    assert first.check_hostname and first.verify_mode is ssl.CERT_REQUIRED
