"""What each call to a provider cost. Never what was asked: no query text reaches the ledger."""

from dataclasses import asdict, dataclass
from typing import Protocol
from uuid import UUID

import structlog
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from anveshak.core.common.db import Database

log = structlog.get_logger(__name__)


@dataclass(frozen=True)
class LLMCall:
    node: str
    provider: str
    model: str
    tier: str
    status: str
    tokens_in: int | None = None
    tokens_out: int | None = None
    latency_ms: int = 0
    run_id: UUID | None = None
    principal_id: UUID | None = None
    route: str = "default"  # default, fallback or escalated
    shadow_cost_usd: float | None = (
        None  # what the provider's paid plan would have charged; None: no price known
    )


@dataclass(frozen=True)
class ProviderCall:
    provider: str
    endpoint: str
    status: int | None = None
    latency_ms: int = 0
    units: int = 1


class Ledger(Protocol):
    async def llm_call(self, call: LLMCall) -> None: ...
    async def provider_call(self, call: ProviderCall) -> None: ...


class MemoryLedger:
    """For unit tests and replayed eval runs, which spend nothing."""

    def __init__(self) -> None:
        self.llm_calls: list[LLMCall] = []
        self.provider_calls: list[ProviderCall] = []

    async def llm_call(self, call: LLMCall) -> None:
        self.llm_calls.append(call)

    async def provider_call(self, call: ProviderCall) -> None:
        self.provider_calls.append(call)


_LLM = text(
    "INSERT INTO llm_calls (node, provider, model, tier, status, tokens_in, tokens_out, latency_ms,"
    " run_id, principal_id, shadow_cost_usd, route, cache) VALUES (:node, :provider, :model, :tier, :status,"
    " :tokens_in, :tokens_out, :latency_ms, :run_id, :principal_id, :shadow_cost_usd, :route, 'none')"
)
_PROVIDER = text(
    "INSERT INTO provider_calls (provider, endpoint, status, latency_ms, units)"
    " VALUES (:provider, :endpoint, :status, :latency_ms, :units)"
)


class DbLedger:
    def __init__(self, database: Database) -> None:
        self.database = database

    async def llm_call(self, call: LLMCall) -> None:
        values = asdict(call)
        if call.shadow_cost_usd is not None:
            values["shadow_cost_usd"] = round(call.shadow_cost_usd, 6)
        await self._write(_LLM, values)

    async def provider_call(self, call: ProviderCall) -> None:
        await self._write(_PROVIDER, asdict(call))

    async def _write(self, statement, values: dict) -> None:
        # the call has already happened and been paid for: losing its record must not also lose its answer
        try:
            async with self.database.tx() as connection:
                await connection.execute(statement, values)
        except (SQLAlchemyError, OSError) as error:
            log.error("ledger_write_failed", error=type(error).__name__)
