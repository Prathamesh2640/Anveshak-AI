"""The models pinned in models/manifest.json: download them (`fetch`), re-hash (`check`), time (`bench`)."""

import argparse
import asyncio
import hashlib
import json
import statistics
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx

from anveshak.core.common.files import load_retrieval
from anveshak.core.rerank.rerank import file_sha256, load_models

ROOT = Path(__file__).parents[1]
MANIFEST = ROOT / "models" / "manifest.json"


def _files(manifest: dict[str, Any]) -> Iterator[tuple[str, dict[str, Any], dict[str, Any]]]:
    for key, model in manifest.items():
        for entry in model["files"]:
            yield key, model, entry


def fetch(
    manifest_path: Path,
    model_dir: Path,
    ask: Callable[[str], str] = input,
    transport: httpx.BaseTransport | None = None,
) -> int:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    for key, model, entry in _files(manifest):
        print(
            f"{key}: {model['repo']}@{model['revision'][:12]} {entry['path']} {entry['bytes'] / 1e6:.1f} MB"
        )
    print(f"total: {sum(e['bytes'] for _, _, e in _files(manifest)) / 1e6:.1f} MB from huggingface.co")
    if ask("Type yes to download: ").strip() != "yes":
        return 1
    with httpx.Client(follow_redirects=True, timeout=60, transport=transport) as client:
        for key, model, entry in _files(manifest):
            target = model_dir / key / entry["path"]
            target.parent.mkdir(parents=True, exist_ok=True)
            part = target.with_name(target.name + ".part")
            url = f"https://huggingface.co/{model['repo']}/resolve/{model['revision']}/{entry['path']}"
            digest, size = hashlib.sha256(), 0
            with client.stream("GET", url) as response, part.open("wb") as file:
                response.raise_for_status()
                for chunk in response.iter_bytes():
                    size += len(chunk)
                    if size > entry["bytes"]:
                        break
                    digest.update(chunk)
                    file.write(chunk)
            if size != entry["bytes"] or entry["sha256"] not in (None, digest.hexdigest()):
                part.unlink()
                print(f"{key}/{entry['path']}: not the pinned file, removed")
                return 1
            part.replace(target)
            entry["sha256"] = digest.hexdigest()
            manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8", newline="\n")
            print(f"{key}/{entry['path']}: ok")
    return 0


def check(manifest_path: Path, model_dir: Path) -> int:
    bad = 0
    for key, _, entry in _files(json.loads(manifest_path.read_text(encoding="utf-8"))):
        path = model_dir / key / entry["path"]
        good = path.is_file() and file_sha256(path) == entry["sha256"]
        print(f"{key}/{entry['path']}: {'ok' if good else 'MISSING OR CHANGED'}")
        bad += not good
    return 1 if bad else 0


async def _timed(runs: int, call: Callable[[], Any]) -> tuple[float, float]:
    """Median and 95th percentile of the call, in milliseconds."""
    taken = []
    for _ in range(runs):
        started = time.perf_counter()
        await call()
        taken.append((time.perf_counter() - started) * 1000)
    return statistics.median(taken), statistics.quantiles(taken, n=20)[-1]


async def bench(manifest_path: Path, model_dir: Path, report: Path) -> int:
    embedder, reranker = load_models(model_dir, manifest_path)
    if embedder is None or reranker is None:
        print("models are missing: run `python -m scripts.models fetch`")
        return 1
    passage = "A beginner course that teaches SQL joins, grouping and indexes with worked examples. " * 3
    embed = await _timed(200, lambda: embedder.queries(["how do I learn SQL in two weeks"]))
    used = load_retrieval(ROOT / "config" / "retrieval.yaml").retrieval.rerank
    rows = ""
    for count in sorted({used, 50}):  # what search does, and what the latency target is written for
        taken = await _timed(20, lambda: reranker.scores("learn SQL", [passage] * count))  # noqa: B023
        rows += f"| re-rank {count} passages ({reranker.version}) | {taken[0]:.0f} | {taken[1]:.0f} |\n"
    text = (
        "# Model latency\n\n| Step | p50 ms | p95 ms |\n|---|---|---|\n"
        f"| embed one query ({embedder.version}) | {embed[0]:.0f} | {embed[1]:.0f} |\n"
        f"{rows}"
    )
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(text, encoding="utf-8", newline="\n")
    print(text)
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m scripts.models", description=__doc__)
    parser.add_argument("command", choices=["fetch", "check", "bench"])
    command = parser.parse_args().command
    if command == "bench":
        sys.exit(asyncio.run(bench(MANIFEST, ROOT / "models", ROOT / "evals" / "reports" / "model-bench.md")))
    run = fetch if command == "fetch" else check
    sys.exit(run(MANIFEST, ROOT / "models"))


if __name__ == "__main__":
    main()
