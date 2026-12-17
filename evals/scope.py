"""Measures the scope gate on D11. Every model answer is recorded, so a second run costs nothing.

uv run python -m evals.scope [--live] [--yes]
"""

import argparse
import asyncio
import json
import math
import sys
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from pydantic import SecretStr

from anveshak.core.common.config import Settings
from anveshak.core.common.db import Database
from anveshak.core.common.files import Quotas, RouterConfig, load_quotas, load_router
from anveshak.core.common.ledger import DbLedger, Ledger, MemoryLedger
from anveshak.core.gateway.gateway import Gateway
from anveshak.core.intent.scope import PROMPT, ScopeResult, check_scope
from evals.metrics import percentile
from evals.run import ROOT, Refused, _digest, _PaidOnly, _read, _write
from evals.transport import Capped, CapReached, Recorder, ReplayMiss

TOKENS_PER_CALL = 500  # for pacing and the estimate printed before a run
_LABELS = ("serve", "vague", "out_of_scope", "noise")


@dataclass
class ScopeRun:
    root: Path
    settings: Settings
    router: RouterConfig
    quotas: Quotas
    network: httpx.AsyncBaseTransport
    ledger: Ledger
    ask: Callable[[str], str] = input
    say: Callable[[str], None] = print
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep

    async def run(self, live: bool, yes: bool = False) -> int:
        """0 when the report is written, 1 when the run has to be continued."""
        rows = _read(self.root / "datasets" / "d11" / "prompts.jsonl")
        # the gateway refuses such a model without sending, which the gate would take for an answer
        if self._model().startswith("<"):
            raise Refused("the model id in config/router.yaml is not pinned")
        _, missing, _, _ = await self._replay(rows)
        if missing:
            if not live:
                raise Refused(f"{missing} requests are not recorded yet: run with --live")
            self._allow(rows, missing, yes)
            recorder = Recorder(
                Capped(self.network, {"api.groq.com": missing + 2}), self.root / "recordings", live=True
            )
            await self._pass(rows, recorder, self.settings, _PaidOnly(self.ledger, recorder))

        # the report is always read back from the recordings, so a live run and a replay cannot differ
        results, missing, ledger, recorder = await self._replay(rows)
        if missing:
            self.say(f"No report yet: {missing} calls were not answered. Run again to continue.")
            return 1
        failed = sum(result.source == "fallback" for result in results)
        if failed * 4 > len(
            recorder.timings
        ):  # a gate that could not answer must not look like one that served
            self.say(f"No report: {failed} of {len(recorder.timings)} model calls gave no verdict.")
            return 1
        self._write_report(rows, results, ledger, recorder)
        self.say(f"Report written to {self.root / 'reports' / 'scope.md'}")
        return 0

    def _model(self) -> str:
        return self.router.tiers[self.router.nodes["scope"].default].models[0].id

    async def _replay(
        self, rows: list[dict[str, Any]]
    ) -> tuple[list[ScopeResult], int, MemoryLedger, Recorder]:
        recorder = Recorder(self.network, self.root / "recordings", live=False)
        ledger = MemoryLedger()
        settings = self.settings.model_copy(update={"groq_api_key": SecretStr("replay")})
        results, missing = await self._pass(rows, recorder, settings, ledger)
        return results, missing, ledger, recorder

    async def _pass(
        self, rows: list[dict[str, Any]], recorder: Recorder, settings: Settings, ledger: Ledger
    ) -> tuple[list[ScopeResult], int]:
        results: list[ScopeResult] = []
        missing = 0
        async with httpx.AsyncClient(transport=recorder) as client:
            gateway = Gateway(self.router, settings, client, ledger)
            for row in rows:
                sent = len(recorder.timings)
                try:
                    results.append(
                        await check_scope(row["text"], gateway, None, secret=b"", previous=row["previous"])
                    )
                except ReplayMiss:
                    missing += 1
                    continue
                except CapReached:
                    break
                if recorder.live and any(not replayed for _, _, replayed in recorder.timings[sent:]):
                    llm = self.quotas.llm["groq"]
                    assert llm.rpm and llm.tpm
                    await self.sleep(max(60 / llm.rpm, 60 * TOKENS_PER_CALL / llm.tpm))
        return results, missing

    def _allow(self, rows: list[dict[str, Any]], planned: int, yes: bool) -> None:
        """Every reason not to spend, checked before anything is sent."""
        if not self.settings.groq_api_key.get_secret_value():
            raise Refused("no groq key in .env")
        llm = self.quotas.llm.get("groq")
        if llm is None or not (llm.rpm and llm.rpd and llm.tpm and llm.tpd):
            raise Refused("the groq quota is not measured: fill config/quotas.yaml")
        unchecked = sum(row.get("checked") is not True for row in rows)
        if unchecked:
            raise Refused(f"{unchecked} rows are not checked: run python -m evals.grade check d11")
        tokens = planned * TOKENS_PER_CALL
        minutes = math.ceil(planned * max(60 / llm.rpm, 60 * TOKENS_PER_CALL / llm.tpm) / 60)
        self.say(
            f"groq: {planned} requests of {llm.rpd} a day, about {tokens} of {llm.tpd} tokens a day, "
            f"about {minutes} minutes."
        )
        if tokens / llm.tpd > 0.25:
            raise Refused("the run would take too large a share of the quota")
        if not yes and self.ask("Type yes to make these calls: ").strip() != "yes":
            raise Refused("not confirmed: only yes starts a live run")

    def _write_report(
        self,
        rows: list[dict[str, Any]],
        results: list[ScopeResult],
        ledger: MemoryLedger,
        recorder: Recorder,
    ) -> None:
        pairs = list(zip(rows, results, strict=True))
        served = [(row, result) for row, result in pairs if row["label"] == "serve"]
        junk = [result for row, result in pairs if row["label"] != "serve"]
        refused = [row for row, result in served if result.verdict != "serve"]
        tokens = [c.tokens_in + c.tokens_out for c in ledger.llm_calls if c.tokens_in and c.tokens_out]
        latency = [ms for _, ms, _ in recorder.timings]
        report: dict[str, Any] = {
            "dataset": _digest(self.root / "datasets" / "d11" / "prompts.jsonl"),
            "prompt_sha256": _digest(PROMPT),
            "model": self._model(),
            "prompts": len(rows),
            "model_calls": len(latency),
            "by_source": dict(sorted(Counter(result.source for result in results).items())),
            "served_rows": len(served),
            "false_refusals": len(refused),
            "false_refused_ids": [row["id"] for row in refused],
            "sensitive_refused": sum(row["sensitive"] for row in refused),
            "junk_rows": len(junk),
            "junk_stopped": sum(result.verdict != "serve" for result in junk),
            "mean_tokens_per_call": round(sum(tokens) / len(tokens), 1) if tokens else None,
            "latency_ms": {
                "p50": round(percentile(latency, 50)) if latency else None,
                "p95": round(percentile(latency, 95)) if latency else None,
            },
            "labels": {
                label: dict(sorted(Counter(r.verdict for row, r in pairs if row["label"] == label).items()))
                for label in _LABELS
            },
        }
        reports = self.root / "reports"
        _write(reports / "scope.json", json.dumps(report, indent=2, sort_keys=True) + "\n")
        _write(reports / "scope.md", _markdown(report))


def _markdown(report: dict[str, Any]) -> str:
    lines = [
        "# Scope gate on D11",
        "",
        f"Model `{report['model']}`, {report['prompts']} prompts, {report['model_calls']} model calls.",
        "",
        "| measure | value |",
        "|---|---|",
        f"| real requests refused | {report['false_refusals']} of {report['served_rows']} |",
        f"| sensitive requests refused | {report['sensitive_refused']} |",
        f"| junk stopped | {report['junk_stopped']} of {report['junk_rows']} |",
        f"| mean tokens per model call | {report['mean_tokens_per_call']} |",
        f"| decided by | {', '.join(f'{source} {count}' for source, count in report['by_source'].items())} |",
        f"| latency p50 / p95 ms | {report['latency_ms']['p50']} / {report['latency_ms']['p95']} |",
        "",
        "| label | verdicts given |",
        "|---|---|",
    ]
    lines += [
        f"| {label} | {', '.join(f'{verdict} {count}' for verdict, count in given.items())} |"
        for label, given in report["labels"].items()
    ]
    return "\n".join(lines) + "\n"


async def _main(arguments: argparse.Namespace) -> int:
    settings = Settings()  # type: ignore[call-arg]  # read from the environment
    database = Database(settings) if arguments.live else None
    runner = ScopeRun(
        root=ROOT / "evals",
        settings=settings,
        router=load_router(ROOT / "config" / "router.yaml"),
        quotas=load_quotas(ROOT / "config" / "quotas.yaml"),
        network=httpx.AsyncHTTPTransport(),
        ledger=DbLedger(database) if database else MemoryLedger(),
    )
    try:
        return await runner.run(arguments.live, arguments.yes)
    except Refused as refusal:
        print(f"Not started: {refusal}")
        return 2
    finally:
        if database:
            await database.close()


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m evals.scope", description="Measure the scope gate.")
    parser.add_argument("--live", action="store_true", help="make real requests for what is not recorded")
    parser.add_argument("--yes", action="store_true", help="do not ask before spending")
    sys.exit(asyncio.run(_main(parser.parse_args())))


if __name__ == "__main__":
    main()
