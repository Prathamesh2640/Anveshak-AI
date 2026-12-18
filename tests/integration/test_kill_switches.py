"""The kill-switch drill of the stage 4 exit gate: each switch is turned through the admin listener, the api is seen
to obey within 10 seconds (the length of its policy mirror), and the switch is turned back."""

from time import monotonic

from anveshak.core.tenancy.limits import Verdict

from ..unit.fakes import Index
from . import test_admin
from . import test_search_runs as searches
from .test_enforce import search

api = searches.api
admin = test_admin.admin
OBEYED_WITHIN_S = 10


async def turn(admin, name: str, value: bool) -> float:
    """Set a switch through the admin app; how long it took is how late the api could have been."""
    start = monotonic()
    done = await admin.put(f"/admin/flags/{name}", json={"value": value})
    assert done.status_code == 200, done.text
    assert done.json()["flags"][name] is value
    return monotonic() - start


async def test_maintenance_answers_503_within_ten_seconds_and_false_brings_search_back(admin, api):
    mine = await searches.session(api)
    assert (await search(api, mine)).status_code == 200

    took = await turn(admin, "maintenance", True)
    refused = await search(api, mine)

    assert took < OBEYED_WITHIN_S
    assert (refused.status_code, refused.json()["error"]["code"]) == (503, "maintenance")

    await turn(admin, "maintenance", False)
    assert (await search(api, mine)).status_code == 200


async def test_strict_limits_halves_the_plan_and_false_gives_it_back(admin, api):
    mine = await searches.session(api)
    assert (await search(api, mine)).headers["x-ratelimit-limit"] == "4"

    assert await turn(admin, "strict_limits", True) < OBEYED_WITHIN_S
    assert (await search(api, mine)).headers["x-ratelimit-limit"] == "2"

    await turn(admin, "strict_limits", False)
    assert (await search(api, mine)).headers["x-ratelimit-limit"] == "4"


async def test_disable_live_web_stops_lookups_and_false_lets_them_run_again(admin, api):
    looked: list[str] = []

    class Web:
        async def look_up(self, query: str, max_urls: int) -> list[str]:
            looked.append(query)
            return []

    class Slots:  # the real count is shared with everything else that runs today
        async def daily(self, counts, name):
            return Verdict(True, 2, 1, 0, name)

    class Nothing(Index):
        async def hybrid(self, query, vector, filters, n):
            return []

    async def missing(topic: str) -> None:
        pass

    api.use(index=Nothing([]), live=Web(), limits=Slots(), missing=missing)
    mine = await searches.session(api)

    assert await turn(admin, "disable_live_web", True) < OBEYED_WITHIN_S
    assert (await search(api, mine)).status_code == 200
    assert looked == []

    await turn(admin, "disable_live_web", False)
    assert (await search(api, mine)).status_code == 200
    assert len(looked) == 1
