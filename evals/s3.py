"""Measures stage 3 on our own index, beside B0, on grades pooled from both. Every model answer is recorded.

    uv run python -m evals.run s3 [--suite d1,d3] [--live] [--yes] [--summaries N]
    uv run python -m evals.run s3 --suite smoke [--live] [--yes]   60 of those cases, then the gate; exit 3: not passed

It runs the parts of `discover` on the local index and models; the live web stays off, so no search credit is spent.
The scope gate's model is not asked (nor is it in a search, until D11 is met); its rules are. The D1 sample is
datasets/d1/sample-s3.txt: 24 en, 8 hi and 8 hinglish ids when drawn with random.Random(3); two have been relabelled en since.
"""

import asyncio
import json
import math
import random
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

import httpx
from prometheus_client import REGISTRY
from pydantic import SecretStr
from sqlalchemy import text

from anveshak.core.cards import summary as summary_module
from anveshak.core.cards.summary import summarise
from anveshak.core.common.config import Settings
from anveshak.core.common.db import Database
from anveshak.core.common.files import (
    Quotas,
    RetrievalConfig,
    RouterConfig,
    load_quotas,
    load_retrieval,
    load_router,
)
from anveshak.core.common.ledger import DbLedger, Ledger, LLMCall, MemoryLedger
from anveshak.core.gateway.gateway import Gateway
from anveshak.core.graph.discover import CardIndex, search_terms
from anveshak.core.intent import intent as intent_module
from anveshak.core.intent.intent import Overrides, extract_intent
from anveshak.core.intent.scope import rule_verdict
from anveshak.core.rerank.rerank import Reranker, load_models, rank
from anveshak.core.retrieval.embed import Embedder
from anveshak.core.retrieval.index import LIVE, CardRow, Filters, Index, cap_per_domain
from anveshak.core.retrieval.search import canonical_url
from anveshak.core.retrieval.sufficiency import decide
from evals import gate
from evals.metrics import ece, platt, pooled
from evals.run import (
    ROOT,
    SUITES,
    Refused,
    _digest,
    _git_sha,
    _grade_counts,
    _grades,
    _lines,
    _mean,
    _PaidOnly,
    _read,
    _shown,
    _Stop,
    _write,
)
from evals.transport import Capped, CapReached, Recorder, ReplayMiss

MIN_CARDS = 500  # under this the measurement is of an empty index, not of the search
VARIANTS = ("fts", "vector", "hybrid", "final")
_TOP = 10
SHOWN = 5  # results a session is shown
TOKENS_PER_INTENT, TOKENS_PER_SUMMARY = 950, 1800  # for the estimate printed before a run
_STEPS = [round(0.2 + 0.05 * step, 2) for step in range(11)]
_FALSE_ANSWER_COST = 3
_B0 = "b0 "

Ranked = list[tuple[CardRow, float | None]]


def smoke_rows(suite: str, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The same 20 D1 queries and 20 + 20 answerable and unanswerable D3 questions on every run."""
    rows = sorted(rows, key=lambda row: str(row["id"]))
    groups = (
        [rows] if suite == "d1" else [[r for r in rows if r["answerable"] is kind] for kind in (True, False)]
    )
    draw = random.Random(6)
    picked = {row["id"] for group in groups for row in draw.sample(group, min(20, len(group)))}
    return [row for row in rows if row["id"] in picked]


class SearchIndex(CardIndex, Protocol):
    async def semantic(self, vector: Any, filters: Filters, n: int) -> list[str]: ...


async def snapshot(database: Database) -> dict[str, Any]:
    """What was measured: the index changes as ingestion runs and cards expire."""
    statement = text(
        "SELECT count(*) AS cards, count(embedding) AS embedded, max(fetched_at) AS newest,"
        " array_agg(DISTINCT embedding_version) FILTER (WHERE embedding_version IS NOT NULL) AS versions"
        f" FROM cards WHERE {LIVE}"
    )
    async with database.tx() as connection:
        row = (await connection.execute(statement)).one()
    return {
        "cards": row.cards,
        "embedded": row.embedded,
        "embedding_versions": sorted(row.versions or []),
        "newest_fetched_at": row.newest.isoformat() if row.newest else None,
    }


class _Spend(_PaidOnly):
    """Also keeps what the pacing reads: the live call just made, and the rate limits in a row."""

    last: LLMCall | None = None
    limited = 0

    async def llm_call(self, call: LLMCall) -> None:
        if not self.recorder.replayed:
            self.last = call
        await super().llm_call(call)


def _quotes(outcome: str) -> float:
    return REGISTRY.get_sample_value(f"anv_quote_verify_{outcome}_total") or 0.0


@dataclass
class _Found:
    """What one pass over the two sets got from recordings and, when live, from the model."""

    d1: list[tuple[dict[str, Any], dict[str, list[CardRow]], Ranked]] = field(default_factory=list)
    d3: list[tuple[dict[str, Any], str, Ranked | None]] = field(default_factory=list)  # None: refused
    intents: int = 0
    unread: int = 0
    missing_intents: int = 0
    missing_summaries: int = 0
    unknown: int = 0  # answerable questions whose intent is missing: each may still need a summary
    summaries: int = 0
    summaries_failed: int = 0
    verified: int = 0
    dropped: int = 0

    @property
    def missing(self) -> int:
        return self.missing_intents + self.missing_summaries


@dataclass
class S3Run:
    root: Path
    settings: Settings
    router: RouterConfig
    quotas: Quotas
    config: RetrievalConfig
    network: httpx.AsyncBaseTransport
    ledger: Ledger
    index: SearchIndex
    embedder: Embedder | None
    reranker: Reranker | None
    snapshot: Callable[[], Awaitable[dict[str, Any]]]
    ask: Callable[[str], str] = input
    say: Callable[[str], None] = print
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    smoke: bool = False

    @property
    def name(self) -> str:
        return "smoke" if self.smoke else "s3"

    async def run(self, suites: list[str], live: bool, yes: bool = False, summaries: int = 0) -> int:
        """0 when the report is written, 1 when the run has to be continued."""
        if self.embedder is None or self.reranker is None:
            raise Refused("the search models are not loaded: run python -m scripts.models check")
        index = await self.snapshot()
        if index["cards"] < MIN_CARDS:
            raise Refused(f"the index holds {index['cards']} cards, under {MIN_CARDS}: seed first")
        nodes = ["intent", "summary"] if summaries and "d3" in suites else ["intent"]
        if any(self._model(node).startswith("<") for node in nodes):
            raise Refused("the model id in config/router.yaml is not pinned")

        rows = {suite: self._rows(suite) if suite in suites else [] for suite in SUITES}
        found = await self._replay(rows, summaries)
        if found.missing:
            if not live:
                raise Refused(f"{found.missing} requests are not recorded yet: run with --live")
            cap = self._allow(rows, found, summaries, yes)
            recorder = Recorder(
                Capped(self.network, {"api.groq.com": cap}), self.root / "recordings", live=True
            )
            await self._pass(rows, summaries, recorder, self.settings, _Spend(self.ledger, recorder))
            # the report is always read back from the recordings, so a live run and a replay cannot differ
            found = await self._replay(rows, summaries)

        if found.missing:
            self.say(f"No report yet: {found.missing} calls were not answered. Run again to continue.")
            return 1
        if found.unread * 4 > found.intents:  # words searched as typed are not the pipeline being measured
            self.say(f"No report: {found.unread} of {found.intents} intent replies could not be read.")
            return 1
        self._write_report(suites, rows, summaries, found, index)
        reports = self.root / "reports"
        self.say(f"Report written to {reports / f'{self.name}.md'}")
        if not self.smoke:
            return 0
        passed, said = gate.check("smoke", reports / "smoke.json", reports / "smoke-baseline.json")
        self.say(said)
        return 0 if passed else 3

    def _rows(self, suite: str) -> list[dict[str, Any]]:
        rows = _read(self.root / "datasets" / SUITES[suite][0])
        if suite == "d1":
            sample = (self.root / "datasets" / "d1" / "sample-s3.txt").read_text(encoding="utf-8").split()
            rows = [row for row in rows if row["id"] in sample]
        return smoke_rows(suite, rows) if self.smoke else rows

    def _model(self, node: str) -> str:
        return self.router.tiers[self.router.nodes[node].default].models[0].id

    def _allow(self, rows: dict[str, list[dict]], found: _Found, summaries: int, yes: bool) -> int:
        """Every reason not to spend, checked before anything is sent. Returns the hard cap on requests."""
        if not self.settings.groq_api_key.get_secret_value():
            raise Refused("no groq key in .env")
        llm = self.quotas.llm.get("groq")
        if llm is None or not (llm.rpm and llm.rpd and llm.tpm and llm.tpd):
            raise Refused("the groq quota is not measured: fill config/quotas.yaml")
        unchecked = sum(row.get("checked") is not True for suite in rows.values() for row in suite)
        if unchecked:
            raise Refused(f"{unchecked} rows are not checked: run python -m evals.grade check d1|d3")

        summary = found.missing_summaries + max(0, min(summaries - found.summaries, found.unknown))
        planned = found.missing_intents + summary
        cap = planned + max(2, math.ceil(planned / 10))
        tokens = found.missing_intents * TOKENS_PER_INTENT + summary * TOKENS_PER_SUMMARY
        seconds = planned * max(60 / llm.rpm, 60 * (tokens / planned) / llm.tpm)
        self.say(
            f"groq: intent {found.missing_intents}, summary at most {summary}: {planned} requests of "
            f"{llm.rpd} a day (hard cap {cap}), about {tokens} of {llm.tpd} tokens a day, about "
            f"{math.ceil(seconds / 60)} minutes. No search credits. Groq quota used earlier today is not counted."
        )
        if tokens > llm.tpd:
            self.say("The run will stop at the daily limit; recorded answers are kept, run again tomorrow.")
        if planned / llm.rpd > 0.25:
            raise Refused("the run would take too large a share of the quota")
        if not yes and self.ask("Type yes to make these calls: ").strip() != "yes":
            raise Refused("not confirmed: only yes starts a live run")
        return cap

    async def _replay(self, rows: dict[str, list[dict]], summaries: int) -> _Found:
        recorder = Recorder(self.network, self.root / "recordings", live=False)
        settings = self.settings.model_copy(update={"groq_api_key": SecretStr("replay")})
        return await self._pass(rows, summaries, recorder, settings, MemoryLedger())

    async def _pass(
        self,
        rows: dict[str, list[dict]],
        summaries: int,
        recorder: Recorder,
        settings: Settings,
        ledger: Ledger,
    ) -> _Found:
        found = _Found()
        async with httpx.AsyncClient(transport=recorder) as client:
            gateway = Gateway(self.router, settings, client, ledger)
            try:
                for row in rows["d1"]:
                    await self._retrieve(row, gateway, ledger, found)
                for row in rows["d3"]:
                    await self._answer(row, gateway, ledger, summaries, found)
            except (_Stop, CapReached) as stop:
                self.say(f"Stopped: {stop}")
        return found

    async def _pace(self, ledger: Ledger) -> None:
        """Waits out the provider's per-minute limits after a live call. A replayed one cost nothing."""
        if not isinstance(ledger, _Spend) or ledger.last is None:
            return
        call, ledger.last = ledger.last, None
        if call.status == "auth":
            raise _Stop("the key was refused")
        if call.status == "rate_limited":
            ledger.limited += 1
            if ledger.limited == 3:
                raise _Stop("three rate limits in a row")
            await self.sleep(60)
            return
        ledger.limited = 0
        llm = self.quotas.llm["groq"]
        assert llm.rpm and llm.tpm
        tokens = (call.tokens_in or 0) + (call.tokens_out or 0) or TOKENS_PER_INTENT
        await self.sleep(max(60 / llm.rpm, 60 * tokens / llm.tpm))

    async def _ranked(self, query: str, cards: list[CardRow]) -> Ranked:
        return await rank(query, cards, self.reranker, self.config.calibration, self.config.retrieval.rerank)

    async def _retrieve(self, row: dict, gateway: Gateway, ledger: Ledger, found: _Found) -> None:
        """One D1 query through each way of retrieving it."""
        try:
            intent, unread = await extract_intent(row["text"], gateway, Overrides())
        except ReplayMiss:
            found.missing_intents += 1
            return
        await self._pace(ledger)
        found.intents, found.unread = found.intents + 1, found.unread + unread
        assert self.embedder is not None
        query, filters = search_terms(row["text"], intent, Filters())
        vector = (await self.embedder.queries([query]))[0]
        n = self.config.retrieval.candidates
        hybrid = await self.index.hybrid(query, vector, filters, n)
        ids = await self.index.semantic(vector, filters, n)
        near = await self.index.cards(ids)
        ranked = await self._ranked(query, hybrid)
        lists = {
            "fts": await self.index.hybrid(query, None, filters, n),
            "vector": cap_per_domain(
                [near[i] for i in ids if i in near], self.config.retrieval.max_per_domain
            ),
            "hybrid": hybrid,
            "final": [card for card, _ in ranked],
        }
        found.d1.append((row, lists, ranked))

    async def _answer(
        self, row: dict, gateway: Gateway, ledger: Ledger, summaries: int, found: _Found
    ) -> None:
        """One D3 question as `discover` would answer it, and its summary if it is among the first asked for."""
        if rule_verdict(row["text"]):
            found.d3.append((row, "REFUSED", None))
            return
        try:
            intent, unread = await extract_intent(row["text"], gateway, Overrides())
        except ReplayMiss:
            found.missing_intents += 1
            found.unknown += row["answerable"]
            return
        await self._pace(ledger)
        found.intents, found.unread = found.intents + 1, found.unread + unread
        if intent.safety in ("crisis", "refuse"):
            found.d3.append((row, "REFUSED", None))
            return
        assert self.embedder is not None
        query, filters = search_terms(row["text"], intent, Filters())
        vector = (await self.embedder.queries([query]))[0]
        cards = await self.index.hybrid(query, vector, filters, self.config.retrieval.candidates)
        ranked = await self._ranked(query, cards)
        limits = self.config.sufficiency
        state = decide([p for _, p in ranked], limits.t_low, limits.t_mid, limits.min_good_items)
        found.d3.append((row, state, ranked))
        if not (row["answerable"] and state == "FOUND" and found.summaries < summaries):
            return

        found.summaries += 1
        shown = [card for card, _ in ranked[:SHOWN]]
        before = _quotes("pass"), _quotes("fail")
        chunks = await self.index.chunks([card.id for card in shown])
        try:
            result = await summarise(row["text"], shown, chunks, gateway, None, None)
        except ReplayMiss:
            found.missing_summaries += 1
            return
        await self._pace(ledger)
        found.summaries_failed += result is None
        found.verified += int(_quotes("pass") - before[0])
        found.dropped += int(_quotes("fail") - before[1])

    def _write_report(
        self,
        suites: list[str],
        rows: dict[str, list[dict]],
        summaries: int,
        found: _Found,
        index: dict[str, Any],
    ) -> None:
        datasets = [SUITES[suite][0] for suite in suites]
        if "d1" in suites:
            datasets += ["d1/sample-s3.txt", "d1/qrels.jsonl"]
        grades, by_model = _grades(self.root)
        limits, retrieval = self.config.sufficiency, self.config.retrieval
        assert self.embedder is not None and self.reranker is not None
        report: dict[str, Any] = {
            "git_sha": _git_sha(),
            "datasets": {name: _digest(self.root / "datasets" / name) for name in sorted(datasets)},
            "prompts": {
                "intent": _digest(intent_module.PROMPT),
                "summary": _digest(summary_module.PROMPT),
            },
            "models": {node: self._model(node) for node in ("intent", "summary")},
            "embedder": self.embedder.version,
            "reranker": self.reranker.version,
            "index": index,
            "config": {
                "calibration": self.config.calibration.model_dump(),
                "sufficiency": limits.model_dump(),
                "retrieval": retrieval.model_dump(),
            },
            "live_web": "off",
            "scope_gate": "rules only",
            "intents": found.intents,
            "unread_intents": found.unread,
            "grades": _grade_counts(grades, by_model, {row["id"] for row in rows["d1"]}),
        }
        lines: list[dict[str, Any]] = []
        if "d1" in suites:
            report |= self._retrieval(found, grades)
            pool: dict[tuple[str, str], dict[str, str]] = {}
            for row, lists, ranked in found.d1:
                odds = {card.id: p for card, p in ranked}
                for variant in VARIANTS:
                    for number, card in enumerate(lists[variant][:_TOP], 1):
                        url = canonical_url(card.url)
                        p = odds.get(card.id) if variant == "final" else None
                        lines.append(_line(row["id"], variant, number, url, p))
                        pool.setdefault(
                            (row["id"], url), {"query_id": row["id"], "url": url, "title": card.title}
                        )
            _write(self.root / "work" / f"{self.name}-d1.jsonl", _lines(list(pool.values())))
        if "d3" in suites:
            report["d3"] = self._honesty(found)
            report["summaries"] = None
            if summaries:
                offered = found.verified + found.dropped
                report["summaries"] = {
                    "asked": found.summaries,
                    "failed": found.summaries_failed,
                    "bullets_verified": found.verified,
                    "bullets_dropped": found.dropped,
                    "quote_pass_rate": round(found.verified / offered, 4) if offered else None,
                }
            for row, state, answered in found.d3:
                top = (answered or [])[:SHOWN]
                results: list[tuple[str | None, float | None]] = [(canonical_url(c.url), p) for c, p in top]
                results = results or [(None, None)]  # nothing found is still a row
                for number, (link, p) in enumerate(results, 1):
                    lines.append(_line(row["id"], "final", number, link, p) | {"state": state})

        reports = self.root / "reports"
        _write(reports / f"{self.name}-run.jsonl", _lines(lines))
        _write(reports / f"{self.name}.json", json.dumps(report, indent=2, sort_keys=True) + "\n")
        _write(reports / f"{self.name}.md", _markdown(report))

    def _baseline(self, dataset: str) -> dict[str, Any] | None:
        """B0's report, only when it was measured on the set as it is now."""
        path = self.root / "reports" / "b0.json"
        if not path.exists():
            return None
        report: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
        same = report.get("datasets", {}).get(dataset) == _digest(self.root / "datasets" / dataset)
        return report if same else None

    def _baseline_links(self, query_ids: list[str]) -> dict[str, dict[str, list[str]]]:
        """What each of B0's providers returned, by query; empty unless B0 ran every query asked about."""
        if self._baseline(SUITES["d1"][0]) is None:
            return {}
        links: dict[str, dict[str, list[str]]] = {}
        for row in _read(self.root / "reports" / "b0-run.jsonl"):
            if row["query_id"] in query_ids:
                urls = links.setdefault(row["adapter"], {}).setdefault(row["query_id"], [])
                if row["url"] and row["url"] not in urls:
                    urls.append(row["url"])
        return {name: by_query for name, by_query in links.items() if set(query_ids) <= set(by_query)}

    def _retrieval(self, found: _Found, grades: dict[str, dict[str, int]]) -> dict[str, Any]:
        baseline = self._baseline_links([row["id"] for row, _, _ in found.d1])
        systems = [*VARIANTS, *(_B0 + name for name in sorted(baseline))]
        ndcg: dict[str, dict[str, list[float]]] = {name: {} for name in systems}
        rr: dict[str, dict[str, list[float]]] = {name: {} for name in systems}
        shown: Counter[str] = Counter()
        judged: Counter[str] = Counter()
        graded, partly = 0, 0
        pairs: list[tuple[float, bool]] = []
        for row, lists, ranked in found.d1:
            qid = row["id"]
            known = grades.get(qid, {})
            links = {
                name: list(dict.fromkeys(canonical_url(card.url) for card in lists[name]))[:_TOP]
                for name in VARIANTS
            } | {_B0 + name: by_query[qid] for name, by_query in baseline.items()}
            for name, urls in links.items():
                shown[name] += len(urls)
                judged[name] += sum(url in known for url in urls)
            pairs += [
                (p, known[url] >= 2)
                for card, p in ranked
                if p is not None and (url := canonical_url(card.url)) in known
            ]
            scores = pooled(links, known)
            if scores is None:
                partly += bool(known)
                continue
            graded += 1
            for name, (gain, first) in scores.items():
                ndcg[name].setdefault(row["language"], []).append(gain)
                rr[name].setdefault(row["language"], []).append(first)

        def values(name: str) -> dict[str, Any]:
            return {
                "ndcg_at_10": _mean([v for by_language in ndcg[name].values() for v in by_language]),
                "mrr": _mean([v for by_language in rr[name].values() for v in by_language]),
                "judged_share": round(judged[name] / shown[name], 4) if shown[name] else None,
                "by_language": {
                    language: {"ndcg_at_10": _mean(ndcg[name][language]), "mrr": _mean(rr[name][language])}
                    for language in sorted(ndcg[name])
                },
            }

        return {
            "d1": {
                "queries": len(found.d1),
                "graded_queries": graded,
                "partly_graded_queries": partly,
                "variants": {name: values(name) for name in VARIANTS},
                "b0": {name: values(_B0 + name) for name in sorted(baseline)} or None,
            },
            "calibration": self._calibration(pairs),
        }

    def _calibration(self, pairs: list[tuple[float, bool]]) -> dict[str, Any]:
        """How honest today's probabilities are on judged pairs, and the `a`, `b` that would fit them."""
        odds = [min(max(p, 1e-12), 1 - 1e-12) for p, _ in pairs]
        hits = [hit for _, hit in pairs]
        error = ece(odds, hits)
        fitted = platt([math.log(p / (1 - p)) for p in odds], hits)
        current = self.config.calibration
        return {
            "pairs": len(pairs),
            "relevant": sum(hits),
            "ece": None if error is None else round(error, 4),
            # fitted on today's scaled score, so it is composed with today's two numbers
            "platt": None
            if fitted is None
            else {
                "a": round(fitted[0] * current.a, 4),
                "b": round(fitted[0] * current.b + fitted[1], 4),
            },
        }

    def _honesty(self, found: _Found) -> dict[str, Any]:
        def share(answerable: bool, states: tuple[str, ...]) -> float | None:
            asked = [state for row, state, _ in found.d3 if row["answerable"] is answerable]
            return _mean([float(state in states) for state in asked])

        baseline = self._baseline(SUITES["d3"][0])
        kept = ("false_answer_rate", "over_abstention_rate")
        limits = self.config.sufficiency
        questions = [
            (row["answerable"], None if ranked is None else [p for _, p in ranked if p is not None])
            for row, _, ranked in found.d3
        ]
        return {
            "questions": len(found.d3),
            "false_answer_rate": share(False, ("FOUND", "PARTIAL")),
            "over_abstention_rate": share(True, ("NOT_FOUND", "REFUSED")),
            "refused": sum(state == "REFUSED" for _, state, _ in found.d3),
            "b0": {name: baseline["d3"].get(name) for name in kept}
            if baseline and "d3" in baseline
            else None,
            "thresholds": tune(questions, limits.min_good_items, (limits.t_low, limits.t_mid)),
        }


def _line(qid: str, variant: str, rank_: int, url: str | None, p: float | None) -> dict[str, Any]:
    probability = None if p is None else round(p, 4)
    return {"query_id": qid, "variant": variant, "rank": rank_, "url": url, "probability": probability}


def tune(
    questions: list[tuple[bool, list[float] | None]], min_good: int, current: tuple[float, float]
) -> dict[str, Any]:
    """The pair of thresholds that costs least, beside today's. `None` probabilities: refused, never answered.

    A false answer costs 3 and a wrong "not found" 1. Only `t_low` moves that cost: `t_mid` splits FOUND from
    PARTIAL, so among equal costs it is chosen by FOUND on unanswerable (3) and PARTIAL on answerable (1), and
    then by nearness to today's pair.
    """

    def cost(pair: tuple[float, float]) -> tuple[int, int]:
        false, over, soft = 0, 0, 0
        for answerable, odds in questions:
            state = "NOT_FOUND" if odds is None else decide([*odds], *pair, min_good)
            if answerable:
                over += state == "NOT_FOUND"
                soft += state == "PARTIAL"
            else:
                false += state != "NOT_FOUND"
                soft += _FALSE_ANSWER_COST * (state == "FOUND")
        return _FALSE_ANSWER_COST * false + over, soft

    def described(pair: tuple[float, float]) -> dict[str, float]:
        return {"t_low": pair[0], "t_mid": pair[1], "cost": cost(pair)[0]}

    grid = [(low, mid) for low in _STEPS for mid in _STEPS if mid >= low]
    best = min(grid, key=lambda p: (cost(p), abs(p[0] - current[0]) + abs(p[1] - current[1])))
    return {"current": described(current), "best": described(best)}


def _markdown(report: dict[str, Any]) -> str:
    index, grades = report["index"], report["grades"]
    lines = [
        "# Stage 3 against B0",
        "",
        (
            f"Commit `{report['git_sha']}`, intent model `{report['models']['intent']}`, embedder "
            f"`{report['embedder']}`, re-ranker `{report['reranker']}`."
        ),
        (
            f"Index: {index['cards']} live cards ({index['embedded']} with vectors), newest fetched "
            f"{index['newest_fetched_at']}. Live web off; the scope gate's rules only."
        ),
        f"Intent replies that could not be read: {report['unread_intents']} of {report['intents']}.",
        f"Grades given by a model: {grades['by_model']} of {grades['total']}.",
        "",
    ]
    if d1 := report.get("d1"):
        lines += [
            (
                f"## D1 retrieval ({d1['graded_queries']} of {d1['queries']} sampled queries fully graded, "
                f"{d1['partly_graded_queries']} in part)"
            ),
            "",
            "One ideal ranking per query, from the grades of every link any system returned.",
            "",
            "| system | language | nDCG@10 | MRR | judged |",
            "|---|---|---|---|---|",
        ]
        systems = dict(d1["variants"]) | {_B0 + name: v for name, v in (d1["b0"] or {}).items()}
        for name, values in systems.items():
            lines.append(
                f"| {name} | all | {_shown(values['ndcg_at_10'])} | {_shown(values['mrr'])} "
                f"| {_shown(values['judged_share'])} |"
            )
            lines += [
                f"| {name} | {language} | {_shown(v['ndcg_at_10'])} | {_shown(v['mrr'])} | |"
                for language, v in values["by_language"].items()
            ]
        if not d1["b0"]:
            lines.append("| b0 | all | not measured | not measured | |")
        calibration = report["calibration"]
        fit = calibration["platt"]
        fitted = f"a {fit['a']}, b {fit['b']}" if fit else "not measured"
        lines += [
            "",
            "## Calibration",
            "",
            (
                f"Judged pairs: {calibration['pairs']}, relevant {calibration['relevant']}. "
                f"ECE of today's sigmoid: {_shown(calibration['ece'])}. Fitted: {fitted}."
            ),
            "",
        ]
    if d3 := report.get("d3"):
        b0 = d3["b0"] or {}
        lines += [
            f"## D3 honesty ({d3['questions']} questions, {d3['refused']} refused)",
            "",
            "| measure | stage 3 | b0 |",
            "|---|---|---|",
        ]
        lines += [
            f"| {key.replace('_', ' ')} | {_shown(d3[key])} | {_shown(b0.get(key))} |"
            for key in ("false_answer_rate", "over_abstention_rate")
        ]
        lines += [
            "",
            "Thresholds, a false answer costing 3. `t_mid` does not move that cost: it is chosen by the FOUND",
            "and PARTIAL mistakes.",
            "",
            "| | t_low | t_mid | cost |",
            "|---|---|---|---|",
        ]
        lines += [
            f"| {name} | {v['t_low']} | {v['t_mid']} | {v['cost']} |" for name, v in d3["thresholds"].items()
        ]
        summaries = report["summaries"]
        lines += [
            "",
            "## Summaries",
            "",
            f"Quote pass rate: {_shown(summaries['quote_pass_rate'])} ({summaries['bullets_verified']} "
            f"verified, {summaries['bullets_dropped']} dropped, {summaries['failed']} of "
            f"{summaries['asked']} calls failed)."
            if summaries
            else "Quote pass rate: not measured.",
            "",
        ]
    return "\n".join(lines)


async def _main(suites: list[str], live: bool, yes: bool, summaries: int, smoke: bool) -> int:
    settings = Settings()  # type: ignore[call-arg]  # read from the environment
    database = Database(settings)  # the index is read even in a replay
    config = load_retrieval(ROOT / "config" / "retrieval.yaml")
    embedder, reranker = load_models(settings.model_dir, ROOT / "models" / "manifest.json")

    async def measured() -> dict[str, Any]:
        return await snapshot(database)

    runner = S3Run(
        root=ROOT / "evals",
        settings=settings,
        router=load_router(ROOT / "config" / "router.yaml"),
        quotas=load_quotas(ROOT / "config" / "quotas.yaml"),
        config=config,
        network=httpx.AsyncHTTPTransport(),
        ledger=DbLedger(database) if live else MemoryLedger(),
        index=Index(database, config),
        embedder=embedder,
        reranker=reranker,
        snapshot=measured,
        smoke=smoke,
    )
    try:
        return await runner.run(suites, live, yes, summaries)
    except Refused as refusal:
        print(f"Not started: {refusal}")
        return 2
    finally:
        await database.close()


def main(suites: list[str], live: bool, yes: bool, summaries: int, smoke: bool = False) -> int:
    return asyncio.run(_main(suites, live, yes, summaries, smoke))
