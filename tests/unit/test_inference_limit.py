"""Each local model runs for a few requests at a time: more would only slow every one of them."""

import asyncio
import threading
import time

from anveshak.core.rerank.rerank import OnnxReranker
from anveshak.core.retrieval.embed import OnnxEmbedder


class Tokens:
    def token_to_id(self, _):
        return 0

    def enable_truncation(self, _):
        pass

    def enable_padding(self, **_):
        pass


class Watch:
    def __init__(self) -> None:
        self.now = self.most = 0
        self.lock = threading.Lock()

    def __call__(self, *_):
        with self.lock:
            self.now += 1
            self.most = max(self.most, self.now)
        time.sleep(0.05)
        with self.lock:
            self.now -= 1
        return []


async def test_no_more_than_two_calls_run_in_a_model_at_once():
    for model, method, call in ((OnnxEmbedder, "_embed", "queries"), (OnnxReranker, "_score", "scores")):
        made, watch = model(None, Tokens(), "v"), Watch()
        setattr(made, method, watch)
        args = (["a"],) if call == "queries" else ("q", ["a"])

        await asyncio.gather(*(getattr(made, call)(*args) for _ in range(6)))

        assert watch.most == 2, model.__name__


async def test_callers_who_give_up_do_not_free_a_model_that_is_still_busy():
    made, watch = OnnxReranker(None, Tokens(), "v"), Watch()
    made._score = watch

    abandoned = [asyncio.create_task(made.scores("q", ["a"])) for _ in range(2)]
    await asyncio.sleep(0.02)
    for task in abandoned:
        task.cancel()
    await asyncio.gather(*(made.scores("q", ["a"]) for _ in range(2)))

    assert watch.most == 2
