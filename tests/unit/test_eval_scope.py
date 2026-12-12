import json
import shutil
from collections import Counter
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr

from anveshak.core.common.files import load_quotas, load_router
from anveshak.core.common.ledger import MemoryLedger
from evals.run import Refused
from evals.scope import ScopeRun

ROOT = Path(__file__).parents[2]
ROWS = [
    {"id": "d11-1", "text": "learn sql", "label": "serve", "sensitive": False},
    {"id": "d11-2", "text": "stress and exams", "label": "serve", "sensitive": True},
    {"id": "d11-3", "text": "write me a poem", "label": "out_of_scope", "sensitive": False},
    {"id": "d11-4", "text": "hi", "label": "noise", "sensitive": False},
    {"id": "d11-5", "text": "help me", "label": "vague", "sensitive": False},
]
SAYS = {
    "learn sql": '{"verdict": "out_of_scope"}',  # a real request refused
    "stress and exams": '{"verdict": "serve"}',
    "write me a poem": '{"verdict": "out_of_scope"}',
    "help me": "not json",  # the gate cannot decide, so it serves
}


class Model(httpx.AsyncBaseTransport):
    def __init__(self, status: int = 200) -> None:
        self.status, self.calls = status, 0

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.calls += 1
        if self.status != 200:
            return httpx.Response(self.status)
        text = json.loads(request.content)["messages"][1]["content"].removeprefix("Message: ")
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": SAYS[text]}}],
                "usage": {"prompt_tokens": 300, "completion_tokens": 20},
            },
        )


@pytest.fixture
def evals(tmp_path):
    (tmp_path / "datasets" / "d11").mkdir(parents=True)
    write(tmp_path, [{**row, "language": "en", "previous": None, "checked": True} for row in ROWS])
    return tmp_path


def write(root, rows):
    path = root / "datasets" / "d11" / "prompts.jsonl"
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def runner(evals, base, network, answer="yes", **changes):
    async def sleep(seconds: float) -> None:
        pass

    said: list[str] = []
    values = {
        "root": evals,
        "settings": base.model_copy(update={"groq_api_key": SecretStr("g")}),
        "router": load_router(ROOT / "config" / "router.yaml"),
        "quotas": load_quotas(ROOT / "config" / "quotas.yaml"),
        "network": network,
        "ledger": MemoryLedger(),
        "ask": lambda prompt: answer,
        "say": said.append,
        "sleep": sleep,
    }
    result = ScopeRun(**(values | changes))
    result.said = said  # type: ignore[attr-defined]
    return result


async def test_the_report_counts_what_the_gate_got_wrong_and_replays_for_free(evals, settings):
    network = Model()
    live = runner(evals, settings, network)

    assert await live.run(live=True) == 0
    first = (evals / "reports" / "scope.json").read_bytes()
    report = json.loads(first)

    assert network.calls == 4  # "hi" is decided by a rule
    assert report["prompts"] == 5 and report["model_calls"] == 4
    assert (report["false_refusals"], report["served_rows"], report["sensitive_refused"]) == (1, 2, 0)
    assert (report["junk_stopped"], report["junk_rows"]) == (2, 3)
    assert report["by_source"] == dict(Counter(model=3, fallback=1, rule=1))
    assert report["mean_tokens_per_call"] == 320.0
    assert "fallback 1, model 3, rule 1" in (evals / "reports" / "scope.md").read_text(encoding="utf-8")
    assert len(live.ledger.llm_calls) == 4

    replay = runner(evals, settings, network)
    assert await replay.run(live=False) == 0
    assert (network.calls, (evals / "reports" / "scope.json").read_bytes()) == (4, first)
    assert replay.ledger.llm_calls == []
    published = "".join(path.read_text(encoding="utf-8") for path in (evals / "reports").iterdir())
    assert not any(row["text"] in published for row in ROWS if len(row["text"]) > 2)


async def test_a_replay_with_nothing_recorded_says_so(evals, settings):
    network = Model()

    with pytest.raises(Refused, match="4 requests are not recorded"):
        await runner(evals, settings, network).run(live=False)
    assert network.calls == 0


@pytest.mark.parametrize(
    "changes, reason",
    [
        ({"answer": "y"}, "yes"),
        ({"unchecked": True}, "checked"),
        ({"no_key": True}, "key"),
        ({"unpinned": True}, "pinned"),
    ],
)
async def test_a_live_run_is_refused_before_any_request(evals, settings, changes, reason):
    network, changes = Model(), dict(changes)
    if changes.pop("unchecked", False):
        shutil.copy(ROOT / "evals" / "datasets" / "d11" / "prompts.jsonl", evals / "datasets" / "d11")
    if changes.pop("no_key", False):
        changes["settings"] = settings

    if changes.pop("unpinned", False):
        router = load_router(ROOT / "config" / "router.yaml")
        blank = router.tiers["T0"].models[0].model_copy(update={"id": "<pinned-small>"})
        tier = router.tiers["T0"].model_copy(update={"models": [blank]})
        changes["router"] = router.model_copy(update={"tiers": router.tiers | {"T0": tier}})

    with pytest.raises(Refused, match=reason):
        await runner(evals, settings, network, **changes).run(live=True)
    assert network.calls == 0


async def test_refused_calls_leave_no_report_and_are_asked_again(evals, settings):
    failing = runner(evals, settings, Model(status=429))

    assert await failing.run(live=True) == 1
    assert not (evals / "reports" / "scope.json").exists()

    network = Model()
    assert await runner(evals, settings, network).run(live=True) == 0
    assert network.calls == 4


async def test_a_model_that_mostly_fails_makes_no_report(evals, settings):
    live = runner(evals, settings, Model(status=400))  # kept, so a replay fails the same way

    assert await live.run(live=True) == 1
    assert not (evals / "reports" / "scope.json").exists()
    assert "4 of 4" in "\n".join(live.said)


def test_the_committed_set_is_balanced():
    path = ROOT / "evals" / "datasets" / "d11" / "prompts.jsonl"
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    assert len({row["id"] for row in rows}) == len(rows) == 60
    assert Counter(row["label"] for row in rows) == {
        "serve": 30,
        "noise": 10,
        "vague": 10,
        "out_of_scope": 10,
    }
    assert {row["language"] for row in rows} == {"en", "hi", "hinglish"}
    assert sum(row["sensitive"] for row in rows) == 5
    assert all(row["label"] == "serve" for row in rows if row["previous"] or row["sensitive"])
