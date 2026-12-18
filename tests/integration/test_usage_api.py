"""What a caller is told of their own use and what is left of it."""

from datetime import UTC, datetime, time, timedelta
from uuid import UUID

from anveshak.api.app import create_app
from anveshak.core.common.config import Settings

from ..conftest import client_for
from . import test_enforce as enforced
from . import test_search_runs as searches
from .test_enforce import WEB, address, sid_of, today

api = searches.api
remove_created_rows = searches.remove_created_rows
state = enforced.state
switch = enforced.switch


async def usage(api, headers=None) -> dict:
    response = await api.get("/v1/usage", headers=headers or {})
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    return response.json()


def midnight() -> datetime:
    return datetime.combine(datetime.now(UTC).date() + timedelta(days=1), time(), UTC)


async def rolled(maint, headers, days_ago: int, searches_made: int) -> str:
    day = datetime.now(UTC).date() - timedelta(days=days_ago)
    await maint.execute(
        "INSERT INTO usage_daily (principal_id, day, searches, trips, llm_units, tokens, cache_hits)"
        " VALUES ($1, $2, $3, 0, 2, 155, 1)",
        UUID(sid_of(headers)),
        day,
        searches_made,
    )
    return day.isoformat()


async def test_a_session_sees_what_it_used_today_and_what_the_last_seven_days_came_to(api, maint):
    mine, theirs = await searches.session(api), await searches.session(api)
    for _ in range(2):
        await searches.search(api, mine)
    kept = [await rolled(maint, mine, ago, number) for ago, number in ((0, 2), (6, 5))]
    await rolled(maint, mine, 7, 9)  # older than a week
    await rolled(maint, theirs, 1, 4)

    seen = await usage(api, mine)

    today_ = seen["searches_today"]
    assert (today_["limit"], today_["used"], today_["remaining"]) == (20, 2, 18)
    assert datetime.fromisoformat(today_["resets_at"]) == midnight()
    live = seen["live_web_today"]
    assert (live["limit"], live["used"], live["remaining"]) == (2, 0, 2)
    assert datetime.fromisoformat(live["resets_at"]) == midnight()
    assert (seen["plan"], seen["searches_per_minute"], seen["streams"], seen["max_results"]) == (
        "anon",
        4,
        1,
        5,
    )
    assert seen["strict_limits"] is False
    assert seen["days"] == [
        {"day": day, "searches": number, "cache_hits": 1, "llm_calls": 2, "tokens": 155}
        for day, number in zip(kept, (2, 5), strict=True)
    ]


async def test_a_live_lookup_taken_and_a_spent_address_show_in_what_is_left(api, state):
    mine = await searches.session(api)
    await state.set(f"live:p:{sid_of(mine)}:{today()}", 1, ex=60)
    await state.set(f"day:addr_searches:ip:{address(api)}:{today()}", 199, ex=60)

    seen = await usage(api, mine)

    assert seen["live_web_today"]["used"] == 1 and seen["live_web_today"]["remaining"] == 1
    assert seen["searches_today"]["used"] == 0 and seen["searches_today"]["remaining"] == 1


async def test_a_caller_without_a_session_sees_the_numbers_of_their_address(api):
    assert (await enforced.search(api)).status_code == 200

    seen = await usage(api)

    today_ = seen["searches_today"]
    assert (seen["plan"], today_["limit"], today_["used"], today_["remaining"]) == ("keyless", 3, 1, 2)
    assert (seen["live_web_today"]["limit"], seen["live_web_today"]["remaining"]) == (0, 0)
    assert (seen["searches_per_minute"], seen["max_results"], seen["days"]) == (1, 3, [])


async def test_asking_never_creates_a_session(api, maint):
    before = await maint.fetchval("SELECT count(*) FROM principals")

    response = await api.get("/v1/usage", headers=WEB)

    assert response.status_code == 200 and response.json()["plan"] == "keyless"
    assert "set-cookie" not in response.headers and "x-session-token" not in response.headers
    assert await maint.fetchval("SELECT count(*) FROM principals") == before


async def test_the_switches_that_change_limits_are_shown_in_them(api, switch):
    mine = await searches.session(api)
    await switch("strict_limits")

    seen = await usage(api, mine)

    assert seen["strict_limits"] is True
    assert (seen["searches_today"]["limit"], seen["searches_per_minute"], seen["max_results"]) == (10, 2, 2)

    await switch("disable_live_web")
    assert (await usage(api, mine))["live_web_today"]["limit"] == 0


async def test_with_redis_state_down_usage_is_503(dead_port):
    async with client_for(create_app(Settings(redis_state_port=dead_port))) as client:
        response = await client.get("/v1/usage")

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "upstream_unavailable"


async def test_the_first_frame_of_a_stream_says_how_many_searches_are_left(api):
    mine = await searches.session(api)

    body = (await api.post("/v1/search", json={"text": "how do sql joins work"}, headers=mine)).text

    first = body.split("\n\n")[0]
    assert "event: ack" in first and '"remaining": 19' in first


async def test_the_export_holds_this_sessions_daily_usage_and_nobody_elses(api, maint):
    mine, theirs = await searches.session(api), await searches.session(api)
    day = await rolled(maint, mine, 20, 3)  # all of it, not only the week the usage route shows
    await rolled(maint, theirs, 1, 4)

    exported = (await api.get("/v1/sessions/export", headers=mine)).json()

    assert exported["usage_daily"] == [
        {"day": day, "searches": 3, "cache_hits": 1, "llm_calls": 2, "tokens": 155}
    ]


async def test_usage_is_in_the_contract_as_a_read(api):
    assert api.app.openapi()["paths"]["/v1/usage"]["get"]["x-rate-limit-class"] == "read"
