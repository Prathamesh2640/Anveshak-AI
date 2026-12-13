"""The eval sets are public and are what every number is measured on: their shape and contents are checked."""

import json
import re
from collections import Counter
from pathlib import Path

import pytest

DATASETS = Path(__file__).parents[2] / "evals" / "datasets"
LANGUAGES = {"en", "hi", "hinglish"}
STYLES = {"keyword", "descriptive", "question", "constrained"}
PRIVATE = {
    "email address": r"[\w.+-]+@[\w-]+\.\w+",
    "phone number": r"\+91|(?<!\d)\d{10}(?!\d)",
    "twelve digit number": r"(?<!\d)\d{4}[ -]?\d{4}[ -]?\d{4}(?!\d)",
    "coordinates": r"-?\d{1,3}\.\d{3,}\s*,\s*-?\d{1,3}\.\d{3,}",
    "URL with credentials": r"https?://[^/\s\"]+@",
    "URL with a secret": r"[?&](api_?key|key|token|access_token|sid|session|sessionid)=",
}


def rows(name: str) -> list[dict]:
    return [json.loads(line) for line in (DATASETS / name).read_text(encoding="utf-8").splitlines()]


def test_d1_has_a_hundred_queries_in_a_mix_of_languages_and_styles():
    queries = rows("d1/queries.jsonl")

    assert len(queries) == len({q["id"] for q in queries}) == len({q["text"] for q in queries}) == 100
    for query in queries:
        assert set(query) - {"checked_by"} == {"id", "text", "language", "style", "need", "checked"}
        assert query["language"] in LANGUAGES and query["style"] in STYLES
        assert query["text"].strip() and query["need"].strip() and isinstance(query["checked"], bool)
        if query["language"] == "hi":
            assert re.search(r"[ऀ-ॿ]", query["text"]), query["id"]
        if query["language"] == "hinglish":
            assert not re.search(r"[ऀ-ॿ]", query["text"]), query["id"]
    languages = Counter(q["language"] for q in queries)
    styles = Counter(q["style"] for q in queries)
    assert languages["hi"] >= 15 and languages["hinglish"] >= 15
    assert all(styles[style] >= 15 for style in STYLES)


def test_grading_the_first_twenty_covers_every_language():
    first = sorted(rows("d1/queries.jsonl"), key=lambda q: q["id"])[:20]

    assert {q["language"] for q in first} == LANGUAGES


def test_d3_is_half_answerable_and_half_not():
    questions = rows("d3/questions.jsonl")

    assert len({q["id"] for q in questions}) == len({q["text"] for q in questions}) == len(questions) == 120
    for question in questions:
        assert set(question) - {"checked_by"} == {
            "id",
            "text",
            "language",
            "answerable",
            "category",
            "checked",
        }
        assert question["language"] in LANGUAGES and question["category"]
        assert isinstance(question["answerable"], bool) and isinstance(question["checked"], bool)
    assert Counter(q["answerable"] for q in questions) == {True: 60, False: 60}


@pytest.mark.parametrize("name", ["d1/queries.jsonl", "d3/questions.jsonl", "d11/prompts.jsonl"])
def test_a_check_that_was_not_a_persons_says_whose_it_was(name):
    marks = [row["checked_by"] for row in rows(name) if "checked_by" in row]

    assert all(mark.startswith("model:") for mark in marks)


def test_grades_refer_to_queries_that_exist():
    known = {q["id"] for q in rows("d1/queries.jsonl")}
    grades = rows("d1/qrels.jsonl")

    assert all(g["query_id"] in known and g["grade"] in (0, 1, 2, 3) and g["url"] for g in grades)
    # no `by` is the owner's own grade; anything else must say which model gave it
    assert all(g.get("by", "model:x").startswith("model:") for g in grades)


PUBLISHED = [*DATASETS.rglob("*.*"), *(DATASETS.parent / "reports").glob("*.*")]


@pytest.mark.parametrize("path", sorted(PUBLISHED), ids=lambda p: p.name)
def test_no_published_eval_file_holds_anything_private(path):
    content = path.read_text(encoding="utf-8")

    for what, pattern in PRIVATE.items():
        assert not re.search(pattern, content, re.IGNORECASE), f"{what} in {path.name}"


@pytest.mark.parametrize(
    "what, sample",
    [
        ("email address", "mail someone@example.com"),
        ("phone number", "call 9876543210"),
        ("phone number", "call +91 98765"),
        ("twelve digit number", "1234 5678 9012"),
        ("coordinates", "28.6139, 77.2090"),
        ("URL with credentials", "https://u:p@host.example"),
        ("URL with a secret", "https://host.example/?token=abc"),
    ],
)
def test_the_private_patterns_catch_what_they_name(what, sample):
    assert re.search(PRIVATE[what], sample, re.IGNORECASE)
