import json
from pathlib import Path

from evals.grade import check, grade


def write(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")


def read(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


class Keys:
    """Types the given keys, then ends the input the way a closed terminal does."""

    def __init__(self, *keys: str) -> None:
        self.keys = list(keys)
        self.shown: list[str] = []

    def ask(self, prompt: str) -> str:
        self.shown.append(prompt)
        if not self.keys:
            raise EOFError
        return self.keys.pop(0)

    def say(self, line: str) -> None:
        self.shown.append(line)

    @property
    def text(self) -> str:
        return "\n".join(self.shown)


def pooled(root: Path) -> None:
    write(
        root / "datasets" / "d1" / "queries.jsonl",
        [{"id": f"d1-00{n}", "text": f"query {n}", "need": f"need {n}"} for n in (2, 1, 3)],
    )
    write(
        root / "work" / "b0-d1.jsonl",
        [
            {"query_id": "d1-001", "url": "https://a.example/1", "title": "A", "snippet": "plain"},
            {
                "query_id": "d1-001",
                "url": "https://b.example/2",
                "title": "B\x9b2J",
                "snippet": "\x1b[31mred",
            },
            {
                "query_id": "d1-002",
                "url": "https://c.example/3",
                "title": "C",
                "snippet": "line\nquery 9 of 9\u2028\u202eback\U000e0041 क\u200dष",
            },
        ],
    )


def test_grades_are_appended_one_by_one_and_a_restart_resumes(tmp_path):
    pooled(tmp_path)
    qrels = tmp_path / "datasets" / "d1" / "qrels.jsonl"

    first = Keys("7", "3", "q")
    grade(tmp_path, 20, first.ask, first.say)

    assert [(row["query_id"], row["grade"]) for row in read(qrels)] == [("d1-001", 3)]

    second = Keys("o", "2", "1")
    grade(tmp_path, 20, second.ask, second.say)

    assert [(row["query_id"], row["grade"]) for row in read(qrels)] == [
        ("d1-001", 3),
        ("d1-001", 2),
        ("d1-002", 1),
    ]
    assert len({(row["query_id"], row["url"]) for row in read(qrels)}) == 3
    assert "need 1" in second.text and "need 2" in second.text
    assert "https://" in second.text  # only because o was pressed


def test_a_snippet_cannot_drive_the_terminal(tmp_path):
    pooled(tmp_path)
    keys = Keys("s", "s", "s")

    grade(tmp_path, 20, keys.ask, keys.say)

    assert "\x1b" not in keys.text and "\x9b" not in keys.text
    assert "red" in keys.text
    # a page cannot start a line of its own, reverse what is on screen or hide text; Hindi joiners stay
    assert "line query 9 of 9back क\u200dष" in keys.text
    assert not any(c in keys.text for c in ("\u2028", "\u202e", "\U000e0041"))
    assert "https://" not in keys.text
    assert not (tmp_path / "datasets" / "d1" / "qrels.jsonl").exists()


def test_only_the_first_queries_asked_for_are_graded(tmp_path):
    pooled(tmp_path)
    keys = Keys("1", "1", "1")

    grade(tmp_path, 1, keys.ask, keys.say)

    assert len(read(tmp_path / "datasets" / "d1" / "qrels.jsonl")) == 2


def test_checking_keeps_flips_edits_and_drops(tmp_path):
    path = tmp_path / "questions.jsonl"
    rows = [{"id": f"d3-00{n}", "text": f"q{n}", "answerable": True, "checked": False} for n in range(1, 6)]
    write(path, rows)
    keys = Keys("x", "k", "f", "e", "  better  ", "d", "q")

    check(path, True, keys.ask, keys.say)

    assert [(r["id"], r["text"], r["answerable"], r["checked"]) for r in read(path)] == [
        ("d3-001", "q1", True, True),
        ("d3-002", "q2", False, True),
        ("d3-003", "better", True, True),
        ("d3-005", "q5", True, False),
    ]


def test_checking_skips_what_is_already_checked_and_cannot_flip_a_query(tmp_path):
    path = tmp_path / "queries.jsonl"
    write(path, [{"id": "1", "text": "a", "checked": True}, {"id": "2", "text": "b", "checked": False}])
    keys = Keys("f", "k")

    check(path, False, keys.ask, keys.say)

    assert [r["checked"] for r in read(path)] == [True, True]
    assert "answerable" not in read(path)[1]


def sampled(root: Path) -> None:
    """A stage 3 pool, the baseline's pool beside it, and a sample of one of the queries."""
    pooled(root)
    (root / "datasets" / "d1" / "sample-s3.txt").write_text("d1-001\nd1-002\n", encoding="utf-8")
    write(
        root / "work" / "s3-d1.jsonl",
        [
            {"query_id": "d1-001", "url": "https://a.example/1", "title": "Ours A"},
            {"query_id": "d1-001", "url": "https://ours.example/9", "title": "Ours 9"},
            {"query_id": "d1-003", "url": "https://out.example/3", "title": "Outside"},
        ],
    )


def test_the_stage_3_pool_shows_each_ungraded_link_once_and_hides_who_found_it(tmp_path):
    sampled(tmp_path)
    qrels = tmp_path / "datasets" / "d1" / "qrels.jsonl"
    write(qrels, [{"query_id": "d1-001", "url": "https://b.example/2", "grade": 1}])
    keys = Keys("2", "2", "2", "2", "2", "2")

    grade(tmp_path, None, keys.ask, keys.say, pool="s3")

    asked = [(row["query_id"], row["url"]) for row in read(qrels)[1:]]
    assert sorted(asked) == [
        ("d1-001", "https://a.example/1"),
        ("d1-001", "https://ours.example/9"),
        ("d1-002", "https://c.example/3"),  # only the baseline found anything for this one
    ]
    assert "Ours A" in keys.text and "Outside" not in keys.text
    # no snippet: only the baseline has one, so showing it would say who found the link
    assert "plain" not in keys.text and "line query" not in keys.text
    assert all("by" not in row for row in read(qrels))


def test_a_model_that_grades_is_named_on_every_row(tmp_path):
    pooled(tmp_path)
    keys = Keys("3", "q")

    grade(tmp_path, 1, keys.ask, keys.say, by="model:test")

    assert [row["by"] for row in read(tmp_path / "datasets" / "d1" / "qrels.jsonl")] == ["model:test"]


def test_without_a_stage_3_pool_it_says_what_to_run(tmp_path):
    keys = Keys()

    grade(tmp_path, None, keys.ask, keys.say, pool="s3")

    assert "evals.run s3" in keys.text
