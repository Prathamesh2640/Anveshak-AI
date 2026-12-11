from uuid import uuid4

from anveshak.core.common.config import Settings
from anveshak.core.common.db import Database
from anveshak.core.common.ledger import DbLedger, LLMCall, ProviderCall
from evals.run import credits_used


async def test_both_kinds_of_call_are_written_as_the_application_role(maint):
    database = Database(Settings())
    ledger = DbLedger(database)
    try:
        await ledger.llm_call(
            LLMCall("summary", "test", "m", "T1", "ok", tokens_in=3, tokens_out=4, latency_ms=5)
        )
        await ledger.provider_call(ProviderCall("test-ledger", "/search", status=200, latency_ms=7, units=2))

        llm = await maint.fetchrow("SELECT * FROM llm_calls WHERE provider = 'test'")
        search = await maint.fetchrow("SELECT * FROM provider_calls WHERE provider = 'test-ledger'")
        assert (llm["node"], llm["tokens_in"], llm["tokens_out"], llm["cache"]) == ("summary", 3, 4, "none")
        assert (search["endpoint"], search["status"], search["units"]) == ("/search", 200, 2)
    finally:
        await maint.execute("DELETE FROM llm_calls WHERE provider = 'test'")
        await maint.execute("DELETE FROM provider_calls WHERE provider = 'test-ledger'")
        await database.close()


async def test_the_runner_counts_what_a_search_provider_has_been_asked(maint):
    database = Database(Settings())
    name = f"counted-{uuid4().hex[:8]}"
    try:
        ledger = DbLedger(database)
        for _ in range(2):
            await ledger.provider_call(ProviderCall(name, "/search", 200))

        assert await credits_used(database, name, "month") == await credits_used(database, name, "total") == 2
    finally:
        await maint.execute("DELETE FROM provider_calls WHERE provider = $1", name)
        await database.close()
