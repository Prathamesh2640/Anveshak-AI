"""Terminal tool for the owner: check the drafted eval sets, then grade what the search providers returned.

    uv run python -m evals.grade check d1|d3|d11
    uv run python -m evals.grade d1 [--queries 20]

Nothing is lost by stopping: every answer is on disk before the next question.
"""

import argparse
import json
import random
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

ROOT = Path(__file__).parent
FILES = {"d1": "d1/queries.jsonl", "d3": "d3/questions.jsonl", "d11": "d11/prompts.jsonl"}
Ask = Callable[[str], str]
Say = Callable[[str], None]
# what could move the cursor, hide text, reverse it or start a line of its own: C0 and C1 controls, line and
# paragraph separators, bidirectional overrides and tag characters. Hindi's joiners (U+200C, U+200D) stay.
_CONTROLS = {
    code: None
    for code in [
        *range(32),
        *range(127, 160),
        0x2028,
        0x2029,
        *range(0x202A, 0x202F),
        *range(0x2066, 0x206A),
        *range(0xE0000, 0xE0080),
    ]
    if code != ord("\n")
}


def clean(value: str) -> str:
    return value.translate(_CONTROLS)


def _read(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    # split on newlines only: a page may hold U+2028, which splitlines() would cut a JSON row at
    return [json.loads(line) for line in path.read_text(encoding="utf-8").split("\n") if line.strip()]


def _rewrite(path: Path, rows: list[dict[str, Any]]) -> None:
    partial = path.with_suffix(".tmp")
    content = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
    partial.write_text(content, encoding="utf-8", newline="\n")
    partial.replace(path)


def _line(value: str) -> str:
    """Page text on one line, so it cannot draw a prompt or header of its own."""
    return " ".join(clean(value).split())


def _key(ask: Ask, prompt: str, keys: str) -> str:
    """The key pressed, or q when the input ends."""
    while True:
        try:
            answer = ask(prompt).strip().lower()
        except (EOFError, KeyboardInterrupt):
            return "q"
        if len(answer) == 1 and answer in keys:
            return answer


def check(path: Path, can_flip: bool, ask: Ask = input, say: Say = print) -> None:
    rows = _read(path)
    keys = "kefdq" if can_flip else "kedq"
    help_text = "k keep, e edit, " + ("f flip answerable, " if can_flip else "") + "d drop, q quit: "
    for row in [row for row in rows if not row.get("checked")]:
        left = sum(not r.get("checked") for r in rows)
        say(f"\n{row['id']}  ({left} left)\n{clean(row['text'])}")
        for field in (
            "need",
            "language",
            "style",
            "category",
            "answerable",
            "label",
            "previous",
            "sensitive",
        ):
            if row.get(field) is not None:
                say(f"  {field}: {clean(str(row[field]))}")
        key = _key(ask, help_text, keys)
        if key == "q":
            return
        if key == "d":
            rows.remove(row)
        else:
            if key == "f":
                row["answerable"] = not row["answerable"]
            if key == "e":
                try:
                    row["text"] = clean(ask("new text: ")).strip() or row["text"]
                except (EOFError, KeyboardInterrupt):
                    return
            row["checked"] = True
        _rewrite(path, rows)


def grade(root: Path, queries: int, ask: Ask = input, say: Say = print) -> None:
    pool: dict[str, list[dict[str, Any]]] = {}
    for row in _read(root / "work" / "b0-d1.jsonl"):
        pool.setdefault(row["query_id"], []).append(row)
    if not pool:
        say("Nothing to grade yet: run python -m evals.run b0 --suite d1 --live first.")
        return
    qrels = root / "datasets" / "d1" / "qrels.jsonl"
    done = {(row["query_id"], row["url"]) for row in _read(qrels)}
    asked = {row["id"]: row for row in _read(root / "datasets" / "d1" / "queries.jsonl")}
    chosen = sorted(set(pool) & set(asked))[:queries]
    total = sum(len(pool[qid]) for qid in chosen)
    left = sum((qid, row["url"]) not in done for qid in chosen for row in pool[qid])

    started, graded = time.monotonic(), 0
    for position, qid in enumerate(chosen, 1):
        links = list(pool[qid])
        random.Random(qid).shuffle(links)  # the same order every time, and no hint of which provider
        for link in links:
            if (qid, link["url"]) in done:
                continue
            pace = (
                f", about {(time.monotonic() - started) / graded * left / 60:.0f} min left" if graded else ""
            )
            say(f"\nquery {position} of {len(chosen)}, link {total - left + 1} of {total}{pace}")
            say(f"{clean(asked[qid]['text'])}\n  need: {clean(asked[qid].get('need', ''))}")
            say(f"\n{_line(link['title'])}  [{_line(urlsplit(link['url']).hostname or '')}]")
            say(_line(link["snippet"]))
            while True:
                key = _key(
                    ask,
                    "0 off topic, 1 unhelpful, 2 misses one thing, 3 does it; o url, s skip, q quit: ",
                    "0123osq",
                )
                if key != "o":
                    break
                say(clean(link["url"]))
            if key == "q":
                return
            left -= 1
            if key == "s":
                continue
            graded += 1
            qrels.parent.mkdir(parents=True, exist_ok=True)
            with qrels.open("a", encoding="utf-8", newline="\n") as file:
                file.write(json.dumps({"query_id": qid, "url": link["url"], "grade": int(key)}) + "\n")


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="python -m evals.grade", description="Check eval sets and grade results."
    )
    parser.add_argument("action", choices=["check", "d1"])
    parser.add_argument("suite", nargs="?", choices=list(FILES))
    parser.add_argument("--queries", type=int, default=20)
    arguments = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]  # Hindi on Windows
    if arguments.action == "d1":
        grade(ROOT, arguments.queries)
    elif arguments.suite:
        check(ROOT / "datasets" / FILES[arguments.suite], arguments.suite == "d3")
    else:
        parser.error("check needs d1, d3 or d11")


if __name__ == "__main__":
    main()
