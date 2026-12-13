import json
import shutil
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr

from anveshak.core.common.config import Settings
from anveshak.core.common.files import load_quotas, load_router
from anveshak.core.common.ledger import MemoryLedger
from evals.run import Refused, Runner

ROOT = Path(__file__).parents[2]
FIXTURES = ROOT / "tests" / "fixtures" / "eval"
ANSWERS = json.loads((FIXTURES / "providers.json").read_text(encoding="utf-8"))


class Providers(httpx.AsyncBaseTransport):
    """Stands in for the three providers, and counts what really reached them."""

    def __init__(
        self,
        rate_limited: int = 0,
        failing: str = "",
        html_from: str = "",
        odd: httpx.Response | None = None,
        model_statuses: list[int] | None = None,
        html_query: str = "",
    ) -> None:
        self.html_query = html_query  # empty: every query to html_from
        self.model_statuses = list(model_statuses or [])  # one per summary request, then normal
        self.rate_limited, self.failing, self.html_from = rate_limited, failing, html_from
        self.odd = odd or httpx.Response(200, text="<html>sorry</html>")
        self.hosts: list[str] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        host, body = request.url.host, json.loads(request.content)
        self.hosts.append(host)
        if "groq" in host:
            question = body["messages"][1]["content"].split("\n")[0].removeprefix("Question: ")
            if self.model_statuses:
                status = self.model_statuses.pop(0)
                return httpx.Response(status, headers={"retry-after": "1"})
            if self.rate_limited:
                self.rate_limited -= 1
                return httpx.Response(429, headers={"retry-after": "120"})
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": ANSWERS["groq"][question]}}],
                    "usage": {"prompt_tokens": 100, "completion_tokens": 10},
                },
            )
        name = "tavily" if "tavily" in host else "exa"
        if name == self.html_from and body["query"] in (self.html_query or body["query"]):
            return self.odd
        if body["query"] == self.failing:
            return httpx.Response(500)
        results = [
            {
                "url": f"https://{x}.example/page",
                "title": f"TITLE {x}",
                "content": "SNIPPET",
                "text": "SNIPPET",
            }
            for x in ANSWERS[name][body["query"]]
        ]
        return httpx.Response(200, json={"results": results})


def quotas(**search):
    loaded = load_quotas(ROOT / "config" / "quotas.yaml")
    llm = loaded.llm["groq"].model_copy(update={"rpm": 30, "rpd": 1000, "tpm": 8000, "tpd": 200000})
    free = loaded.search["tavily"].model_copy(update={"credits": 1000, "window": "month", **search})
    return loaded.model_copy(update={"llm": {"groq": llm}, "search": {"tavily": free, "exa": free}})


def router(model="test-model"):
    loaded = load_router(ROOT / "config" / "router.yaml")
    tier = loaded.tiers["T1"]
    pinned = tier.models[0].model_copy(update={"id": model})
    return loaded.model_copy(update={"tiers": {"T1": tier.model_copy(update={"models": [pinned]})}})


KEYS = {"groq_api_key": SecretStr("g"), "tavily_api_key": SecretStr("t"), "exa_api_key": SecretStr("e")}


@pytest.fixture
def evals(tmp_path):
    shutil.copytree(FIXTURES / "datasets", tmp_path / "datasets")
    return tmp_path


def runner(evals, base: Settings, network, used=0, answer="yes", **changes) -> Runner:
    async def already_used(provider: str, window: str) -> int:
        return used

    waited: list[float] = []
    said: list[str] = []

    async def sleep(seconds: float) -> None:
        waited.append(seconds)

    values = {
        "root": evals,
        "prompt": ROOT / "prompts" / "b0_summary.v1.txt",
        "settings": base.model_copy(update=KEYS),
        "router": router(),
        "quotas": quotas(),
        "network": network,
        "ledger": MemoryLedger(),
        "used": already_used,
        "ask": lambda prompt: answer,
        "say": said.append,
        "sleep": sleep,
    }
    result = Runner(**(values | changes))
    result.waited, result.said = waited, said  # type: ignore[attr-defined]
    return result


def report(evals) -> dict:
    return json.loads((evals / "reports" / "b0.json").read_text(encoding="utf-8"))


async def test_a_replay_gives_the_same_report_without_a_single_request(evals, settings):
    network = Providers()
    live = runner(evals, settings, network)
    assert await live.run(["d1", "d3"], live=True) == 0
    first = {path.name: path.read_bytes() for path in (evals / "reports").iterdir()}
    sent = len(network.hosts)

    replay = runner(evals, settings, network, settings=settings, router=router(), quotas=quotas())
    assert await replay.run(["d1", "d3"], live=False) == 0

    assert (sent, len(network.hosts)) == (12, 12)
    assert {path.name: path.read_bytes() for path in (evals / "reports").iterdir()} == first
    got, expected = report(evals), json.loads((FIXTURES / "expected.json").read_text(encoding="utf-8"))
    assert {key: got[key] for key in expected} == expected
    assert replay.ledger.llm_calls == replay.ledger.provider_calls == []


async def test_a_query_graded_in_part_is_not_scored(evals, settings):
    qrels = evals / "datasets" / "d1" / "qrels.jsonl"
    lines = qrels.read_text(encoding="utf-8").splitlines()
    qrels.write_text("\n".join(line for line in lines if "c.example" not in line), encoding="utf-8")

    await runner(evals, settings, Providers()).run(["d1"], live=True)

    d1 = report(evals)["d1"]
    assert (d1["graded_queries"], d1["partly_graded_queries"]) == (1, 1)
    assert d1["adapters"]["tavily"]["ndcg_at_10"] == 1.0
    assert d1["adapters"]["exa"]["judged_share"] == 0.5  # of everything returned, not only what is scored


async def test_the_report_says_how_many_grades_a_model_gave_and_what_was_not_measured(evals, settings):
    qrels = evals / "datasets" / "d1" / "qrels.jsonl"
    rows = [json.loads(line) for line in qrels.read_text(encoding="utf-8").splitlines()]
    rows[0]["by"] = "model:test"
    qrels.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")

    await runner(evals, settings, Providers()).run(["d1"], live=True)

    assert report(evals)["grades"] == {"total": len(rows), "by_model": 1}
    assert f"1 of {len(rows)}" in (evals / "reports" / "b0.md").read_text(encoding="utf-8")

    qrels.write_text("", encoding="utf-8")
    await runner(evals, settings, Providers()).run(["d1"], live=True)

    markdown = (evals / "reports" / "b0.md").read_text(encoding="utf-8")
    assert "not measured" in markdown and "None" not in markdown


async def test_a_model_that_mostly_fails_makes_no_baseline(evals, settings, monkeypatch):
    for question in ANSWERS["groq"]:
        monkeypatch.setitem(ANSWERS["groq"], question, "not json")
    live = runner(evals, settings, Providers())

    assert await live.run(["d3"], live=True) == 1
    assert not (evals / "reports" / "b0.json").exists()
    assert "4 of 4" in "\n".join(live.said)


async def test_the_table_warns_when_the_tokens_will_not_fit_in_a_day(evals, settings):
    small = quotas()
    small = small.model_copy(update={"llm": {"groq": small.llm["groq"].model_copy(update={"tpd": 1000})}})
    live = runner(evals, settings, Providers(), quotas=small)

    await live.run(["d3"], live=True)

    table = "\n".join(live.said)
    assert "7200 of 1000 tokens a day" in table and "run again tomorrow" in table
    assert "used earlier today by Groq is not counted" in table


async def test_what_the_providers_said_stays_out_of_the_report_and_run_file(evals, settings):
    await runner(evals, settings, Providers()).run(["d1", "d3"], live=True)

    published = "".join(path.read_text(encoding="utf-8") for path in (evals / "reports").iterdir())
    assert not any(word in published for word in ("TITLE", "SNIPPET", "LLMTEXT"))
    pool = (evals / "work" / "b0-d1.jsonl").read_text(encoding="utf-8")
    assert pool.count("TITLE") == 4  # a, b (also from exa), c and d: each page once per query


async def test_a_second_live_run_plans_only_what_is_missing_and_ledgers_only_that(evals, settings):
    first = runner(evals, settings, Providers())
    await first.run(["d1"], live=True)
    second = runner(evals, settings, Providers())

    await second.run(["d1", "d3"], live=True)

    assert (len(first.ledger.provider_calls), len(second.ledger.provider_calls)) == (4, 4)
    assert len(second.ledger.llm_calls) == 4
    table = "\n".join(second.said)
    assert "tavily        4" in table and "exa           0" in table and "groq          4" in table


@pytest.mark.parametrize(
    "changes, reason",
    [
        ({"quotas": quotas(credits=None)}, "not measured"),
        ({"router": router("<pinned-small>")}, "pinned"),
        ({"tpd": None}, "not measured"),
        ({"settings": "no keys"}, "key"),
        ({"used": 497}, "share"),
        ({"quotas": quotas(credits=10)}, "share"),
        ({"answer": "y"}, "yes"),
        ({"unchecked": True}, "checked"),
    ],
)
async def test_a_live_run_is_refused_before_any_request(evals, settings, changes, reason):
    network, changes = Providers(), dict(changes)
    if changes.pop("unchecked", False):
        path = evals / "datasets" / "d3" / "questions.jsonl"
        path.write_text(path.read_text(encoding="utf-8").replace("true}", "false}", 1), encoding="utf-8")
    if "tpd" in changes:
        full = quotas()
        llm = full.llm["groq"].model_copy(update={"tpd": changes.pop("tpd")})
        changes["quotas"] = full.model_copy(update={"llm": {"groq": llm}})
    if changes.get("settings") == "no keys":
        changes["settings"] = settings

    with pytest.raises(Refused, match=reason):
        await runner(evals, settings, network, **changes).run(["d1", "d3"], live=True)

    assert network.hosts == []


async def test_a_replay_with_nothing_recorded_says_so(evals, settings):
    with pytest.raises(Refused, match="12 requests are not recorded"):
        await runner(evals, settings, Providers()).run(["d1", "d3"], live=False)


async def test_a_rate_limit_is_waited_out_for_at_most_a_minute(evals, settings):
    live = runner(evals, settings, Providers(rate_limited=1))

    assert await live.run(["d3"], live=True) == 0
    assert 60 in live.waited
    assert report(evals)["requests"] == {"groq": 4, "tavily": 4}


async def test_three_rate_limits_in_a_row_end_the_run(evals, settings):
    network = Providers(rate_limited=3)

    assert await runner(evals, settings, network).run(["d3"], live=True) == 1
    assert len(network.hosts) == 4  # one search, three refused summaries
    assert not (evals / "reports" / "b0.json").exists()


@pytest.mark.parametrize("odd", [httpx.Response(200, text="<html>x</html>"), httpx.Response(204)])
async def test_an_answer_that_is_not_json_is_kept_as_an_error_and_replays(evals, settings, odd):
    network = Providers(html_from="exa", odd=odd, html_query="learn sql free")
    assert await runner(evals, settings, network).run(["d1"], live=True) == 0
    sent = len(network.hosts)

    replay = runner(evals, settings, network)

    assert await replay.run(["d1"], live=False) == 0  # no crash, nothing planned
    assert len(network.hosts) == sent
    rows = (evals / "reports" / "b0-run.jsonl").read_text(encoding="utf-8")
    assert '"adapter": "exa", "rank": 1, "url": null, "state": "ERROR"' in rows


async def test_a_failed_request_leaves_no_report_and_is_asked_again(evals, settings):
    failing = runner(evals, settings, Providers(failing="learn sql free"))
    assert await failing.run(["d1"], live=True) == 1
    assert not (evals / "reports" / "b0.json").exists()

    network = Providers()
    assert await runner(evals, settings, network).run(["d1"], live=True) == 0
    assert len(network.hosts) == 2  # the two that failed


async def test_another_failure_ends_the_run_of_rate_limits(evals, settings):
    live = runner(evals, settings, Providers(model_statuses=[429, 429, 500, 429]))

    assert await live.run(["d3"], live=True) == 1

    said = "\n".join(live.said)
    assert "three rate limits" not in said
    assert "ok" in [call.status for call in live.ledger.llm_calls]  # the run went on after the fourth 429
    assert "(status 500): left for the next run" in said


async def test_one_provider_failing_everywhere_makes_no_baseline(evals, settings):
    network = Providers(html_from="exa")  # half of all d1 answers, all of exa's
    live = runner(evals, settings, network)

    assert await live.run(["d1"], live=True) == 1

    said = "\n".join(live.said)
    assert not (evals / "reports" / "b0.json").exists()
    assert "d1 exa: 2 of 2 answers failed: " in said


async def test_a_router_the_gateway_cannot_use_is_a_refusal_not_a_crash(evals, settings):
    tier = router().tiers["T1"]
    other = tier.models[0].model_copy(update={"provider": "elsewhere"})
    broken = router().model_copy(update={"tiers": {"T1": tier.model_copy(update={"models": [other]})}})
    await runner(evals, settings, Providers()).run(["d3"], live=True)  # searches get recorded

    with pytest.raises(Refused, match="router.yaml"):
        await runner(evals, settings, Providers(), router=broken).run(["d3"], live=True)
