"""Runs a pipeline over the eval sets. Every answer is recorded, so a second run costs nothing.

uv run python -m evals.run b0 [--suite d1,d3] [--live] [--yes]
uv run python -m evals.run s3 [--suite d1,d3] [--live] [--yes] [--summaries N]   (see evals/s3.py)
    uv run python -m evals.run s3 --suite smoke [--live] [--yes]   (60 fixed cases, then the gate)
"""

import argparse
import asyncio
import hashlib
import json
import math
import subprocess
import sys
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from pydantic import SecretStr
from sqlalchemy import text

from anveshak.core.common.config import Settings
from anveshak.core.common.db import Database
from anveshak.core.common.files import Quotas, RouterConfig, load_quotas, load_router
from anveshak.core.common.ledger import DbLedger, Ledger, LLMCall, MemoryLedger, ProviderCall
from anveshak.core.common.providers import ProviderError
from anveshak.core.gateway.gateway import Gateway
from anveshak.core.retrieval.search import Exa, Tavily, WebSearch, canonical_url
from evals.b0 import B0Answer, b0
from evals.metrics import ndcg_at_k, percentile, reciprocal_rank
from evals.transport import Capped, CapReached, Recorder, ReplayMiss, settled

ROOT = Path(__file__).parents[1]
HOSTS = {"api.tavily.com": "tavily", "api.exa.ai": "exa", "api.groq.com": "groq"}
SEARCH: dict[str, type[Tavily] | type[Exa]] = {"tavily": Tavily, "exa": Exa}
SUITES = {"d1": ("d1/queries.jsonl", ["tavily", "exa"]), "d3": ("d3/questions.jsonl", ["tavily"])}
TOKENS_PER_SUMMARY = 1800  # only for the time estimate printed before a run


class Refused(Exception):
    """The run did not start: nothing was sent."""


class _Stop(Exception):
    """A live run cannot usefully go on. What was recorded is kept."""


@dataclass(frozen=True)
class Item:
    suite: str
    row: dict[str, Any]
    adapter: str


class _PaidOnly:
    """A replayed answer cost nothing, so it must not count against the quota."""

    def __init__(self, ledger: Ledger, recorder: Recorder) -> None:
        self.ledger, self.recorder = ledger, recorder

    async def llm_call(self, call: LLMCall) -> None:
        if not self.recorder.replayed:
            await self.ledger.llm_call(call)

    async def provider_call(self, call: ProviderCall) -> None:
        if not self.recorder.replayed:
            await self.ledger.provider_call(call)


async def credits_used(database: Database, provider: str, window: str) -> int:
    statement = text(
        "SELECT coalesce(sum(units), 0) FROM provider_calls WHERE provider = :provider"
        " AND (CAST(:total AS boolean) OR created_at >= date_trunc('month', now()))"
    )
    async with database.tx() as connection:
        result = await connection.execute(statement, {"provider": provider, "total": window == "total"})
        return int(result.scalar_one())


def _read(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    # newlines only: a page may hold U+2028, which splitlines() would cut a JSON row at
    return [json.loads(line) for line in path.read_text(encoding="utf-8").split("\n") if line.strip()]


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8", newline="\n")


def _lines(rows: list[dict[str, Any]]) -> str:
    return "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)


def _digest(path: Path) -> str:
    # read as text first: the same file must hash the same after a Windows checkout
    content = path.read_text(encoding="utf-8") if path.exists() else ""
    return hashlib.sha256(content.encode()).hexdigest()


def _mean(values: list[float]) -> float | None:
    return round(sum(values) / len(values), 4) if values else None


def _grades(root: Path) -> tuple[dict[str, dict[str, int]], set[tuple[str, str]]]:
    """Grades by query and canonical link, and which of them a model gave (the row has a `by`).

    An owner's grade is never replaced by a model's.
    """
    grades: dict[str, dict[str, int]] = {}
    by_model: set[tuple[str, str]] = set()
    for row in _read(root / "datasets" / "d1" / "qrels.jsonl"):
        qid, url = row["query_id"], canonical_url(row["url"])
        model = bool(row.get("by"))
        if model and url in grades.get(qid, {}) and (qid, url) not in by_model:
            continue
        grades.setdefault(qid, {})[url] = row["grade"]
        (by_model.add if model else by_model.discard)((qid, url))
    return grades, by_model


def _grade_counts(
    grades: dict[str, dict[str, int]], by_model: set[tuple[str, str]], query_ids: set[str]
) -> dict[str, int]:
    return {
        "total": sum(len(grades.get(qid, {})) for qid in query_ids),
        "by_model": sum(qid in query_ids for qid, _ in by_model),
    }


def _shown(value: object) -> object:
    """A number that could not be had is said so, never printed as one."""
    return "not measured" if value is None else value


def _git_sha() -> str:
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=False
    ).stdout.strip()


@dataclass
class Runner:
    root: Path
    prompt: Path
    settings: Settings
    router: RouterConfig
    quotas: Quotas
    network: httpx.AsyncBaseTransport
    ledger: Ledger
    used: Callable[[str, str], Awaitable[int]]
    ask: Callable[[str], str] = input
    say: Callable[[str], None] = print
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep

    async def run(self, suites: list[str], live: bool, yes: bool = False) -> int:
        """0 when the report is written, 1 when the run has to be continued."""
        items = [
            Item(suite, row, adapter)
            for suite in suites
            for row in _read(self.root / "datasets" / SUITES[suite][0])
            for adapter in SUITES[suite][1]
        ]
        planned = await self._plan(items)
        if not live:
            if planned.total():
                raise Refused(f"{planned.total()} requests are not recorded yet: run with --live")
            recorder = Recorder(self.network, self.root / "recordings", live=False)
        else:
            await self._allow(suites, items, planned, yes)
            caps = {
                host: planned[name] + max(2, math.ceil(planned[name] / 10)) for host, name in HOSTS.items()
            }
            recorder = Recorder(Capped(self.network, caps), self.root / "recordings", live=True)
        return await self._execute(suites, items, recorder)

    async def _ask(
        self, item: Item, client: httpx.AsyncClient, settings: Settings, ledger: Ledger
    ) -> B0Answer:
        key: SecretStr = getattr(settings, f"{item.adapter}_api_key")
        search: WebSearch = SEARCH[item.adapter](key, client, ledger)
        model = Gateway(self.router, settings, client, ledger) if item.suite == "d3" else None
        try:
            return await b0(item.row["text"], search, model, self.prompt.read_text(encoding="utf-8"))
        except ProviderError as error:
            if error.status is None or not settled(error.status):  # a settled answer is on disk already
                raise
            return B0Answer([], "ERROR")

    async def _plan(self, items: list[Item]) -> Counter[str]:
        """Walk the whole run on recordings alone; every miss is a request a live run would pay for."""
        recorder = Recorder(self.network, self.root / "recordings", live=False)
        settings = self._replay_settings()
        planned: Counter[str] = Counter()
        async with httpx.AsyncClient(transport=recorder) as client:
            for item in items:
                try:
                    await self._ask(item, client, settings, MemoryLedger())
                except ReplayMiss as miss:
                    planned[HOSTS[miss.host]] += 1
                    if item.suite == "d3" and HOSTS[miss.host] != "groq":
                        planned["groq"] += 1  # the summary that follows this search
                except ProviderError as error:  # nothing was sent: the gateway cannot use the router
                    raise Refused(f"{error}: check config/router.yaml") from error
        return planned

    async def _allow(self, suites: list[str], items: list[Item], planned: Counter[str], yes: bool) -> None:
        """Every reason not to spend, checked before anything is sent."""
        searches = sorted({name for suite in suites for name in SUITES[suite][1]})
        models = ["groq"] if "d3" in suites else []

        for name in searches + models:
            if not getattr(self.settings, f"{name}_api_key").get_secret_value():
                raise Refused(f"no {name} key in .env")
        if models and self._model().startswith("<"):
            raise Refused("the model id in config/router.yaml is not pinned")
        for name in searches:
            quota = self.quotas.search.get(name)
            if quota is None or quota.credits is None or quota.window is None:
                raise Refused(f"the {name} quota is not measured: fill config/quotas.yaml")
        for name in models:
            llm = self.quotas.llm.get(name)
            if llm is None or not (llm.rpm and llm.rpd and llm.tpm and llm.tpd):
                raise Refused(f"the {name} quota is not measured: fill config/quotas.yaml")
        unchecked = {item.row["id"] for item in items if item.row.get("checked") is not True}
        if unchecked:
            raise Refused(f"{len(unchecked)} rows are not checked: run python -m evals.grade check d1|d3")

        table = ["provider    planned  hard cap  limit            used so far  after run"]
        too_much = []
        for name in searches + models:
            count = planned[name]
            cap = count + max(2, math.ceil(count / 10))
            if name in models:
                llm = self.quotas.llm[name]
                assert llm.rpd and llm.rpm and llm.tpm
                share, limit, used = count / llm.rpd, f"{llm.rpd} / day", "-"
                allowed = 0.25
            else:
                quota = self.quotas.search[name]
                assert quota.credits and quota.window
                spent = await self.used(name, quota.window)
                share = (spent + count) / quota.credits
                limit, used, allowed = f"{quota.credits} / {quota.window}", str(spent), 0.5
            table.append(f"{name:<12}{count:>3}{cap:>13}  {limit:<17}{used:<13}{share:.0%}")
            if share > allowed:
                too_much.append(f"{name} {share:.0%} (at most {allowed:.0%})")
        if models and planned["groq"]:
            llm = self.quotas.llm["groq"]
            assert llm.rpm and llm.tpm and llm.tpd
            minutes = planned["groq"] * max(60 / llm.rpm, 60 * TOKENS_PER_SUMMARY / llm.tpm) / 60
            table.append(f"Groq pacing {llm.rpm} rpm, {llm.tpm} tpm: about {math.ceil(minutes)} minutes.")
            tokens = planned["groq"] * TOKENS_PER_SUMMARY
            table.append(f"Groq tokens: about {tokens} of {llm.tpd} tokens a day.")
            if tokens > llm.tpd:
                table.append(
                    "The run will stop at the daily limit; recorded answers are kept, run again tomorrow."
                )
        table.append("Replayed requests cost nothing. Quota used earlier today by Groq is not counted.")
        self.say("\n".join(table))

        if too_much:
            raise Refused(f"the run would take too large a share of the quota: {', '.join(too_much)}")
        if not yes and self.ask("Type yes to make these calls: ").strip() != "yes":
            raise Refused("not confirmed: only yes starts a live run")

    def _model(self) -> str:
        return self.router.tiers[self.router.nodes["summary"].default].models[0].id

    async def _execute(self, suites: list[str], items: list[Item], recorder: Recorder) -> int:
        answers: list[tuple[Item, B0Answer]] = []
        timings: list[tuple[str, int]] = []
        failed, limited, stopped = 0, 0, ""
        ledger = _PaidOnly(self.ledger, recorder)
        async with httpx.AsyncClient(transport=recorder) as client:
            try:
                for item in items:
                    while True:
                        start = len(recorder.timings)
                        try:
                            answer = await self._ask(
                                item,
                                client,
                                self.settings if recorder.live else self._replay_settings(),
                                ledger,
                            )
                        except ProviderError as error:
                            if error.kind == "rate_limited":
                                limited += 1
                                if limited == 3:
                                    raise _Stop("three rate limits in a row") from error
                                await self.sleep(min(error.retry_after or 5, 60))
                                continue
                            if error.kind in ("auth", "config") or error.status in (402, 432, 433):
                                raise _Stop(f"{error} (status {error.status})") from error
                            status = f" (status {error.status})" if error.status else ""
                            self.say(f"{item.row['id']} {error}{status}: left for the next run")
                            failed, limited = failed + 1, 0
                            break
                        limited = 0
                        answers.append((item, answer))
                        timings += [(HOSTS[host], ms) for host, ms, _ in recorder.timings[start:]]
                        await self._pace(recorder.timings[start:], answer)
                        break
            except (_Stop, CapReached) as stop:
                stopped = str(stop)

        self._write_pool(answers)
        # per provider: one that fails on every query must not hide behind another that works
        for suite in suites:
            for adapter in SUITES[suite][1]:
                asked = [
                    (item.row["id"], a.state)
                    for item, a in answers
                    if (item.suite, item.adapter) == (suite, adapter)
                ]
                bad = [row_id for row_id, state in asked if state == "ERROR"]
                if bad:
                    summary = (
                        f"{suite} {adapter}: {len(bad)} of {len(asked)} answers failed: {', '.join(bad)}"
                    )
                    self.say(summary)
                    if len(bad) * 2 > len(asked):
                        stopped = summary
        if stopped or failed:
            self.say(f"No report yet: {stopped or f'{failed} requests failed'}. Run again to continue.")
            return 1
        self._write_report(suites, answers, timings)
        self.say(f"Report written to {self.root / 'reports' / 'b0.md'}")
        return 0

    def _replay_settings(self) -> Settings:
        """A replay needs no real key: headers are not part of a recording."""
        keys = {f"{name}_api_key": SecretStr("replay") for name in HOSTS.values()}
        return self.settings.model_copy(update=keys)

    async def _pace(self, sent: list[tuple[str, int, bool]], answer: B0Answer) -> None:
        if not any(HOSTS[host] == "groq" and not replayed for host, _, replayed in sent):
            return
        llm = self.quotas.llm["groq"]
        assert llm.rpm and llm.tpm
        await self.sleep(max(60 / llm.rpm, 60 * (answer.tokens_in + answer.tokens_out) / llm.tpm))

    def _write_pool(self, answers: list[tuple[Item, B0Answer]]) -> None:
        """What there is to grade: each page once per query, whichever provider found it."""
        pool: dict[tuple[str, str], dict[str, Any]] = {}
        for item, answer in answers:
            if item.suite != "d1":
                continue
            for hit in answer.hits:
                url = canonical_url(hit.url)
                pool.setdefault(
                    (item.row["id"], url),
                    {"query_id": item.row["id"], "url": url, "title": hit.title, "snippet": hit.snippet},
                )
        if pool:
            _write(self.root / "work" / "b0-d1.jsonl", _lines(list(pool.values())))

    def _write_report(
        self, suites: list[str], answers: list[tuple[Item, B0Answer]], timings: list[tuple[str, int]]
    ) -> None:
        files = [SUITES[suite][0] for suite in suites] + (["d1/qrels.jsonl"] if "d1" in suites else [])
        report: dict[str, Any] = {
            "git_sha": _git_sha(),
            "datasets": {name: _digest(self.root / "datasets" / name) for name in sorted(files)},
            "prompt_sha256": _digest(self.prompt),
            "model": self._model(),
            "requests": dict(sorted(Counter(name for name, _ in timings).items())),
            "latency_ms": {
                name: {
                    "p50": round(percentile([ms for host, ms in timings if host == name], 50)),
                    "p95": round(percentile([ms for host, ms in timings if host == name], 95)),
                }
                for name in sorted({host for host, _ in timings})
            },
        }
        grades, by_model = _grades(self.root)
        graded = {item.row["id"] for item, _ in answers if item.suite == "d1"}
        report["grades"] = _grade_counts(grades, by_model, graded)
        if "d1" in suites:
            report["d1"] = self._retrieval([a for a in answers if a[0].suite == "d1"], grades)
        if "d3" in suites:
            report["d3"] = _honesty([a for a in answers if a[0].suite == "d3"])

        rows = [
            {"query_id": item.row["id"], "adapter": item.adapter, "rank": rank, "url": url, "state": a.state}
            for item, a in answers
            for rank, url in enumerate([canonical_url(hit.url) for hit in a.hits] or [None], 1)
        ]
        reports = self.root / "reports"
        _write(reports / "b0-run.jsonl", _lines(rows))
        _write(reports / "b0.json", json.dumps(report, indent=2, sort_keys=True) + "\n")
        _write(reports / "b0.md", _markdown(report))

    def _retrieval(
        self, answers: list[tuple[Item, B0Answer]], grades: dict[str, dict[str, int]]
    ) -> dict[str, Any]:
        def urls(answer: B0Answer) -> list[str]:
            return list(dict.fromkeys(canonical_url(hit.url) for hit in answer.hits))

        pools: dict[str, set[str]] = {}
        for item, answer in answers:
            pools.setdefault(item.row["id"], set()).update(urls(answer))
        # a query counts once every link returned for it is judged: otherwise the ideal ranking is a guess
        complete = {qid for qid, pool in pools.items() if qid in grades and pool <= set(grades[qid])}

        adapters = {}
        for adapter in SUITES["d1"][1]:
            ndcg: dict[str, list[float]] = {}
            rr: dict[str, list[float]] = {}
            shown, judged = 0, 0
            for item, answer in answers:
                if item.adapter != adapter:
                    continue
                qid, found = item.row["id"], urls(answer)
                shown, judged = shown + len(found), judged + sum(url in grades.get(qid, {}) for url in found)
                if qid in complete:
                    ranked = [grades[qid][url] for url in found]
                    language = item.row["language"]
                    ndcg.setdefault(language, []).append(ndcg_at_k(ranked, list(grades[qid].values())))
                    rr.setdefault(language, []).append(reciprocal_rank(ranked))
            adapters[adapter] = {
                "ndcg_at_10": _mean([value for values in ndcg.values() for value in values]),
                "mrr": _mean([value for values in rr.values() for value in values]),
                "judged_share": round(judged / shown, 4) if shown else None,
                "by_language": {
                    language: {"ndcg_at_10": _mean(ndcg[language]), "mrr": _mean(rr[language])}
                    for language in sorted(ndcg)
                },
            }
        return {
            "queries": len(pools),
            "graded_queries": len(complete),
            "partly_graded_queries": len((pools.keys() & grades.keys()) - complete),
            "adapters": adapters,
        }


def _honesty(answers: list[tuple[Item, B0Answer]]) -> dict[str, Any]:
    def share(answerable: bool, state: str) -> float | None:
        # a reply that could not be read says nothing either way: it is counted in `errors` instead
        states = [
            a.state for item, a in answers if item.row["answerable"] is answerable and a.state != "ERROR"
        ]
        return _mean([float(found == state) for found in states])

    asked = [a for _, a in answers if a.tokens_in]
    return {
        "questions": len(answers),
        "false_answer_rate": share(False, "FOUND"),
        "over_abstention_rate": share(True, "NOT_FOUND"),
        "errors": sum(a.state == "ERROR" for _, a in answers),
        "mean_tokens_in": _mean([float(a.tokens_in) for a in asked]),
        "mean_tokens_out": _mean([float(a.tokens_out) for a in asked]),
    }


def _markdown(report: dict[str, Any]) -> str:
    lines = [
        "# Baseline B0",
        "",
        f"Search top five, then one summary. Commit `{report['git_sha']}`, model `{report['model']}`.",
        "",
    ]
    if d1 := report.get("d1"):
        lines += [
            f"## D1 retrieval ({d1['graded_queries']} of {d1['queries']} queries graded)",
            "",
            f"Grades given by a model: {report['grades']['by_model']} of {report['grades']['total']}.",
            "",
            "| adapter | language | nDCG@10 | MRR | judged |",
            "|---|---|---|---|---|",
        ]
        for name, values in d1["adapters"].items():
            lines.append(
                f"| {name} | all | {_shown(values['ndcg_at_10'])} | {_shown(values['mrr'])} "
                f"| {_shown(values['judged_share'])} |"
            )
            lines += [
                f"| {name} | {language} | {_shown(v['ndcg_at_10'])} | {_shown(v['mrr'])} | |"
                for language, v in values["by_language"].items()
            ]
        lines.append("")
    if d3 := report.get("d3"):
        lines += [f"## D3 honesty ({d3['questions']} questions)", "", "| measure | value |", "|---|---|"]
        lines += [
            f"| {key.replace('_', ' ')} | {_shown(value)} |"
            for key, value in d3.items()
            if key != "questions"
        ]
        lines.append("")
    lines += ["## Latency", "", "| provider | requests | p50 ms | p95 ms |", "|---|---|---|---|"]
    lines += [
        f"| {name} | {report['requests'][name]} | {v['p50']} | {v['p95']} |"
        for name, v in report["latency_ms"].items()
    ]
    return "\n".join(lines) + "\n"


async def _main(arguments: argparse.Namespace) -> int:
    settings = Settings()  # type: ignore[call-arg]  # read from the environment
    database = Database(settings) if arguments.live else None

    async def used(provider: str, window: str) -> int:
        return await credits_used(database, provider, window) if database else 0

    runner = Runner(
        root=ROOT / "evals",
        prompt=ROOT / "prompts" / "b0_summary.v1.txt",
        settings=settings,
        router=load_router(ROOT / "config" / "router.yaml"),
        quotas=load_quotas(ROOT / "config" / "quotas.yaml"),
        network=httpx.AsyncHTTPTransport(),
        ledger=DbLedger(database) if database else MemoryLedger(),
        used=used,
    )
    try:
        return await runner.run(arguments.suite.split(","), arguments.live, arguments.yes)
    except Refused as refusal:
        print(f"Not started: {refusal}")
        return 2
    finally:
        if database:
            await database.close()


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m evals.run", description="Run an eval pipeline.")
    parser.add_argument("pipeline", choices=["b0", "s3"])
    parser.add_argument("--suite", default="d1,d3")
    parser.add_argument("--live", action="store_true", help="make real requests for what is not recorded")
    parser.add_argument("--yes", action="store_true", help="do not ask before spending")
    parser.add_argument("--summaries", type=int, default=0, help="s3: also summarise this many FOUND answers")
    arguments = parser.parse_args()
    smoke = arguments.suite == "smoke"
    suites = list(SUITES) if smoke else arguments.suite.split(",")
    if not set(suites) <= set(SUITES) or (smoke and arguments.pipeline != "s3"):
        parser.error(f"--suite takes {', '.join(SUITES)}, or smoke alone with s3")
    if arguments.pipeline == "s3":
        from evals import s3  # it builds on this module

        sys.exit(s3.main(suites, arguments.live, arguments.yes, arguments.summaries, smoke))
    sys.exit(asyncio.run(_main(arguments)))


if __name__ == "__main__":
    main()
