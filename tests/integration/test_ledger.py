from anveshak.core.common.config import Settings
from anveshak.core.common.db import Database
from anveshak.core.common.ledger import DbLedger, LLMCall, ProviderCall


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
