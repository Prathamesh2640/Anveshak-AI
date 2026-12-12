import json

import httpx
import pytest

from evals.transport import Capped, CapReached, Recorder, ReplayMiss


class Provider(httpx.AsyncBaseTransport):
    """Stands in for the network: counts what would really have been sent."""

    def __init__(self, status: int = 200) -> None:
        self.status, self.calls = status, 0

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.calls += 1
        return httpx.Response(
            self.status, json={"n": self.calls}, headers={"set-cookie": "s=1", "retry-after": "2"}
        )


async def post(
    transport, body: dict, host: str = "api.example", headers: dict | None = None
) -> httpx.Response:
    async with httpx.AsyncClient(transport=transport) as client:
        return await client.post(f"https://{host}/search", json=body, headers=headers)


async def test_no_key_is_ever_written(tmp_path):
    keys = {"Authorization": "Bearer gsk_one", "x-api-key": "exa-two", "x-goog-api-key": "goog-three"}

    await post(Recorder(Provider(), tmp_path, live=True), {"q": "a"}, headers=keys)

    (recording,) = tmp_path.iterdir()
    text = recording.read_text(encoding="utf-8")
    for secret in ("gsk_one", "exa-two", "goog-three", "set-cookie"):
        assert secret not in text


async def test_the_same_request_is_sent_once_whatever_the_order_of_its_fields(tmp_path):
    provider = Provider()
    recorder = Recorder(provider, tmp_path, live=True)

    first = await post(recorder, {"a": 1, "b": 2})
    second = await post(recorder, {"b": 2, "a": 1})

    assert (provider.calls, len(list(tmp_path.iterdir()))) == (1, 1)
    assert first.json() == second.json() == {"n": 1}
    assert second.headers["retry-after"] == "2"
    assert [replayed for _, _, replayed in recorder.timings] == [False, True]


async def test_a_replay_without_a_recording_sends_nothing(tmp_path):
    provider = Provider()

    with pytest.raises(ReplayMiss):
        await post(Recorder(provider, tmp_path, live=False), {"q": "never seen"})

    assert provider.calls == 0


@pytest.mark.parametrize("status", [401, 429, 500])
async def test_a_failed_answer_is_not_kept_so_it_can_be_asked_again(tmp_path, status):
    provider = Provider(status)
    recorder = Recorder(provider, tmp_path, live=True)

    await post(recorder, {"q": "a"})
    await post(recorder, {"q": "a"})

    assert provider.calls == 2
    assert list(tmp_path.iterdir()) == []


async def test_a_refused_request_is_kept_so_a_replay_refuses_it_too(tmp_path):
    provider = Provider(400)
    recorder = Recorder(provider, tmp_path, live=True)

    await post(recorder, {"q": "a"})
    second = await post(recorder, {"q": "a"})

    assert (provider.calls, second.status_code) == (1, 400)


async def test_a_replayed_body_is_byte_for_byte_what_arrived(tmp_path):
    raw = b'{"title": "caf\xe9 \xff"}'  # not valid UTF-8

    class Latin(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, content=raw)

    recorder = Recorder(Latin(), tmp_path, live=True)
    await post(recorder, {"q": "a"})

    assert (await post(recorder, {"q": "a"})).content == raw


async def test_the_cap_stops_the_request_before_it_leaves():
    provider = Provider()
    capped = Capped(provider, {"api.example": 2})
    await post(capped, {"q": 1})
    await post(capped, {"q": 2})

    with pytest.raises(CapReached):
        await post(capped, {"q": 3})

    assert provider.calls == 2


async def test_a_host_with_no_cap_is_refused():
    provider = Provider()

    with pytest.raises(CapReached):
        await post(Capped(provider, {"api.example": 5}), {"q": 1}, host="elsewhere.example")

    assert provider.calls == 0


async def test_replays_cost_nothing_against_the_cap(tmp_path):
    recorder = Recorder(Capped(Provider(), {"api.example": 1}), tmp_path, live=True)

    for _ in range(3):
        await post(recorder, {"q": "same"})

    recording = json.loads(next(tmp_path.iterdir()).read_text(encoding="utf-8"))
    assert recorder.timings[1] == ("api.example", recording["elapsed_ms"], True)
