"""`/v1/trust` against the real redis-state: the day's counters as they are, nothing taken from them."""

from anveshak.api.app import create_app
from anveshak.core.common.config import Settings

from ..conftest import client_for


async def test_trust_reads_the_days_counters_and_takes_nothing():
    app = create_app(Settings())
    async with client_for(app) as client:
        state = app.state.redis_state
        first = await client.get("/v1/trust")
        before = await state.keys("pool:*")
        second = await client.get("/v1/trust")

        assert first.status_code == second.status_code == 200, first.text
        assert await state.keys("pool:*") == before
    quota = first.json()["quota"]
    assert {row["name"] for row in quota} >= {"groq", "gemini"}
    assert all(row["level"] in {"plenty", "low", "out"} for row in quota)
    assert "set-cookie" not in first.headers
