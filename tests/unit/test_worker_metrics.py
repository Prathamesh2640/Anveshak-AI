"""The worker's metrics listener: where it binds, and how far behind the queue is."""

import asyncio

import httpx
from redis.exceptions import RedisError

from anveshak.workers.metrics import LAG, queue_lag, serve

NOW_MS = 1_800_000_000_000


class Queue:
    """The sorted set arq keeps: job id -> when it may run, in milliseconds."""

    def __init__(self, jobs: dict[str, int]) -> None:
        self.jobs = jobs

    async def zrangebyscore(self, name, low, high, *, start, num, withscores):
        assert (name, low, start, num, withscores) == ("arq:queue", "-inf", 0, 1, True)
        due = sorted((score, job) for job, score in self.jobs.items() if score <= high)
        return [(job, float(score)) for score, job in due[:num]]


class Down:
    async def zrangebyscore(self, *args, **kwargs):
        raise RedisError("down")


async def test_the_lag_is_the_wait_of_the_oldest_due_job():
    jobs = {"old": NOW_MS - 90_000, "new": NOW_MS - 1_000, "later": NOW_MS + 3_600_000}

    assert await queue_lag(Queue(jobs), NOW_MS) == 90


async def test_an_empty_or_only_deferred_queue_has_no_lag():
    assert await queue_lag(Queue({}), NOW_MS) == 0
    assert await queue_lag(Queue({"later": NOW_MS + 1}), NOW_MS) == 0


async def test_the_listener_binds_where_it_is_told_and_reports_the_lag():
    running = serve("127.0.0.1", 0, Queue({"old": 0}), every_s=0.01)
    try:
        host, port = running.server.server_address[:2]
        await asyncio.sleep(0.05)
        async with httpx.AsyncClient() as client:
            text = (await client.get(f"http://127.0.0.1:{port}/metrics")).text
    finally:
        await running.stop()

    assert host == "127.0.0.1"
    assert "anv_queue_lag_seconds " in text and LAG._value.get() > 0
    assert running.watcher.done()


async def test_a_store_that_is_down_does_not_end_the_watching():
    running = serve("127.0.0.1", 0, Down(), every_s=0.01)
    try:
        await asyncio.sleep(0.05)
        assert not running.watcher.done()
    finally:
        await running.stop()
