"""POST /v1/search as a stream of events, and stopping one."""

import asyncio
import contextlib
import json
from dataclasses import replace
from uuid import uuid4

import pytest
from redis.exceptions import RedisError

from anveshak.api import search as search_api
from anveshak.api.app import create_app
from anveshak.api.sessions import current_principal
from tests.conftest import client_for
from tests.unit.fakes import Embedder, Gateway, Index, Reranker, card

QUERY = "how do sql joins work"


class Store:
    """The few Redis commands the stream and the cache use."""

    def __init__(self) -> None:
        self.kept: dict[str, str] = {}

    async def get(self, key):
        return self.kept.get(key)

    async def set(self, key, value, ex, nx=False):
        assert ex > 0
        if nx and key in self.kept:
            return None
        self.kept[key] = str(value)
        return True

    async def exists(self, key):
        return int(key in self.kept)

    async def incr(self, key):
        self.kept[key] = str(int(self.kept.get(key, 0)) + 1)

    async def eval(self, script, keys, key, owner):  # the one script used: let go of a lock that is ours
        return int(self.kept.get(key) == owner and self.kept.pop(key) is not None)

    async def delete(self, *keys):
        for key in keys:
            self.kept.pop(key, None)


class Down:
    async def get(self, key):
        raise RedisError("down")

    async def set(self, key, value, ex, nx=False):
        raise RedisError("down")

    async def exists(self, key):
        raise RedisError("down")

    async def eval(self, *args):
        raise RedisError("down")

    async def delete(self, *keys):
        raise RedisError("down")


class Stalled(Index):
    """Summaries never come."""

    def __init__(self, cards, wait: float = 30) -> None:
        super().__init__(cards)
        self.wait, self.stopped = wait, False

    async def chunks(self, card_ids, per_card=3):
        try:
            await asyncio.sleep(self.wait)
        except asyncio.CancelledError:
            self.stopped = True
            raise
        return await super().chunks(card_ids)


class Broken(Index):
    async def chunks(self, card_ids, per_card=3):
        raise RuntimeError("secret words in a traceback")


@pytest.fixture
async def api(settings):
    app = create_app(settings)
    async with client_for(app) as client:

        def use(**changes):
            app.state.deps = replace(app.state.deps, **changes)

        state = Store()
        use(
            gateway=Gateway(),
            index=Index([card(n) for n in range(1, 8)]),
            embedder=Embedder(),
            reranker=Reranker(),
            cache=Store(),
            state=state,
            live=None,
            missing=None,
            semantic=None,  # the unit tests keep no answers in the real redis-cache
        )
        client.use, client.app, client.state = use, app, state
        yield client


def frames(body: str) -> list[tuple[int, str, dict]]:
    found = []
    for block in body.split("\n\n"):
        if block and not block.startswith(":"):
            number, name, data = (line.split(": ", 1)[1] for line in block.split("\n"))
            found.append((int(number), name, json.loads(data)))
    return found


def names(body: str) -> list[str]:
    return [name for _, name, _ in frames(body)]


async def stream(client, text=QUERY, **body):
    return await client.post("/v1/search", json={"text": text} | body)


async def running(store: Store) -> str:
    async with asyncio.timeout(2):
        while not (found := [key for key in store.kept if key.startswith("run:")]):
            await asyncio.sleep(0.01)
    return found[0].removeprefix("run:")


async def test_the_answer_comes_as_numbered_events_with_an_acknowledgement_first(api):
    response = await stream(api)

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert (response.headers["cache-control"], response.headers["x-accel-buffering"]) == ("no-store", "no")
    sent = frames(response.text)
    assert [name for _, name, _ in sent] == [
        "ack",
        "intent",
        "state",
        *["card"] * 3,
        *["summary"] * 3,
        "done",
    ]
    assert [number for number, _, _ in sent] == list(range(1, len(sent) + 1))
    assert sent[0][2]["run_id"] == sent[-1][2]["run_id"] and sent[0][2]["thread_id"]
    assert sent[0][2]["remaining"] == 3  # today's searches, as the open limits of a unit test count them
    assert not [key for key in api.state.kept if key.startswith(("run:", "cancel:"))]


async def test_a_cached_answer_is_streamed_under_a_new_run_id(api):
    gateway = Gateway()
    api.use(gateway=gateway, index=Stalled([card(1)], wait=1.0))

    first, second = frames((await stream(api)).text), frames((await stream(api)).text)

    assert gateway.nodes.count("intent") == 1
    assert [name for _, name, _ in second] == [name for _, name, _ in first]
    assert second[0][2]["run_id"] == second[-1][2]["run_id"] != first[0][2]["run_id"]
    assert (
        first[-1][2]["latency_ms"] >= 500 > second[-1][2]["latency_ms"]
    )  # its own time, not the first one's


async def test_a_quiet_stream_is_kept_alive(api, monkeypatch):
    monkeypatch.setattr(search_api, "KEEPALIVE_S", 0.05)
    api.use(index=Stalled([card(1)], wait=0.5))

    body = (await stream(api)).text

    assert ": keep-alive\n\n" in body and names(body)[-1] == "done"


async def test_a_stream_that_takes_too_long_is_closed_with_an_error(api, monkeypatch):
    monkeypatch.setattr(search_api, "STREAM_S", 0.3)
    index = Stalled([card(1)])
    api.use(index=index)

    sent = frames((await stream(api)).text)

    assert sent[-1][1:] == ("error", {"code": "timeout", "recoverable": True})
    await asyncio.sleep(0.05)
    assert index.stopped


async def test_a_failure_after_the_start_is_an_event_that_says_nothing_about_it(api):
    api.use(index=Broken([card(1)]))

    body = (await stream(api)).text

    _, name, data = frames(body)[-1]
    assert name == "error" and data["code"] == "internal" and data["trace_id"] and not data["recoverable"]
    assert "secret" not in body


async def test_a_cancelled_stream_stops_within_a_second(api):
    index = Stalled([card(1)])
    api.use(index=index)
    started = asyncio.create_task(stream(api))
    run_id = await running(api.state)
    loop = asyncio.get_running_loop()
    asked = loop.time()

    cancel = await api.post(f"/v1/search/{run_id}/cancel")
    response = await started

    assert cancel.status_code == 202 and cancel.json() == {"cancelled": True}
    assert loop.time() - asked < 1 and index.stopped
    assert frames(response.text)[-1][1:] == ("done", {"run_id": run_id, "cancelled": True})


async def test_cancelling_a_run_that_is_not_running_is_404(api):
    response = await api.post(f"/v1/search/{uuid4()}/cancel")

    assert response.status_code == 404 and response.json()["error"]["code"] == "not_found"


async def test_cancel_with_the_store_down_is_503_and_a_stream_still_answers(api):
    api.use(state=Down())

    assert (await api.post(f"/v1/search/{uuid4()}/cancel")).status_code == 503
    assert names((await stream(api)).text)[-1] == "done"


async def test_a_client_that_goes_away_stops_the_work(api):
    index = Stalled([card(1)])
    api.use(index=index)
    body = json.dumps({"text": QUERY}).encode()
    messages = [{"type": "http.request", "body": body, "more_body": False}]
    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "method": "POST",
        "path": "/v1/search",
        "raw_path": b"/v1/search",
        "query_string": b"",
        "headers": [(b"content-type", b"application/json"), (b"host", b"test")],
        "scheme": "https",
        "server": ("test", 443),
        "client": ("127.0.0.1", 1),
    }

    async def receive():
        if messages:
            return messages.pop()
        await asyncio.sleep(0.3)
        return {"type": "http.disconnect"}

    async def send(_):
        pass

    async with asyncio.timeout(3):
        await api.app(scope, receive, send)
    await asyncio.sleep(0.05)

    assert index.stopped
    assert not [key for key in api.state.kept if key.startswith("run:")]


async def test_a_run_stopped_before_its_safety_was_judged_is_not_kept(api, monkeypatch):
    kept = []

    async def save_run(*args):
        kept.append(args)

    monkeypatch.setattr(search_api, "save_run", save_run)
    monkeypatch.setattr(search_api, "STREAM_S", 0.3)

    class Slow(Gateway):
        async def complete(self, node, system, user, **kwargs):
            await asyncio.sleep(30)

    api.use(gateway=Slow())
    api.app.dependency_overrides[current_principal] = uuid4  # a session, with no database behind it

    sent = frames((await stream(api)).text)

    assert sent[-1][1] == "error" and kept == []


async def test_the_slot_is_given_back_when_the_client_is_gone_before_the_first_byte(api, monkeypatch):
    held, freed = [], []

    async def hold(key, run, limit, ttl_s=130):
        held.append((key, run))
        return True

    async def release(key, run):
        freed.append((key, run))

    monkeypatch.setattr(api.app.state.limits, "hold_stream", hold)
    monkeypatch.setattr(api.app.state.limits, "release_stream", release)
    messages = [{"type": "http.request", "body": json.dumps({"text": QUERY}).encode(), "more_body": False}]
    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "method": "POST",
        "path": "/v1/search",
        "raw_path": b"/v1/search",
        "query_string": b"",
        "headers": [(b"content-type", b"application/json"), (b"host", b"test")],
        "scheme": "https",
        "server": ("test", 443),
        "client": ("127.0.0.1", 1),
    }

    async def receive():
        return messages.pop() if messages else {"type": "http.disconnect"}

    async def send(_):
        raise OSError("the client is gone")

    with contextlib.suppress(Exception):
        async with asyncio.timeout(3):
            await api.app(scope, receive, send)

    assert len(held) == 1 and freed == held
