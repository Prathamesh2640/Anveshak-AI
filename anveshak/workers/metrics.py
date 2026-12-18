"""The worker's own /metrics listener, and how far behind its queue is."""

import asyncio
import time
from contextlib import suppress
from dataclasses import dataclass
from wsgiref.simple_server import WSGIServer

import structlog
from arq.constants import default_queue_name
from prometheus_client import Gauge, start_http_server
from redis.asyncio import Redis
from redis.exceptions import RedisError

LAG = Gauge("anv_queue_lag_seconds", "How long the oldest due job has been in the queue")
log = structlog.get_logger(__name__)


async def queue_lag(state: Redis, now_ms: int) -> float:
    """Seconds the oldest due job in arq's queue has waited; 0 when nothing is due.
    ponytail: arq keeps a job there until it ends, so a running one counts; job_timeout bounds that."""
    oldest = await state.zrangebyscore(default_queue_name, "-inf", now_ms, start=0, num=1, withscores=True)
    return (now_ms - oldest[0][1]) / 1000 if oldest else 0.0


async def _watch(state: Redis, every_s: float) -> None:
    while True:
        try:
            LAG.set(await queue_lag(state, time.time_ns() // 1_000_000))
        except RedisError as error:
            log.warning("queue_lag_unread", error=type(error).__name__)
        await asyncio.sleep(every_s)


@dataclass
class Running:
    server: WSGIServer
    watcher: asyncio.Task[None]

    async def stop(self) -> None:
        self.watcher.cancel()
        with suppress(asyncio.CancelledError):
            await self.watcher
        self.server.shutdown()
        self.server.server_close()


def serve(bind: str, port: int, state: Redis, every_s: float = 15) -> Running:
    server, _ = start_http_server(port, addr=bind)
    return Running(server, asyncio.create_task(_watch(state, every_s)))
