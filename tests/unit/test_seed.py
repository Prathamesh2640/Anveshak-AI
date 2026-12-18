import pytest

from anveshak.core.common.files import LLMQuota
from anveshak.core.common.providers import ProviderError
from anveshak.workers.ingest import CardBudget, by_call
from anveshak.workers.seed import LISTS, Refused, read_list, recard, seed

DRAFT = "# DRAFT\nhttps://one.example/feed\n"


class Queue:
    def __init__(self) -> None:
        self.jobs: list[tuple] = []

    async def enqueue_job(self, name: str, *args, _job_id: str):
        if any(job_id == _job_id for _, _, job_id in self.jobs):
            return None
        self.jobs.append((name, args, _job_id))
        return object()


def lists(folder, **files: str):
    for name in LISTS.values():
        (folder / name).write_text(files.get(name.removesuffix(".txt"), "# nothing\n"), encoding="utf-8")
    return folder


def test_a_list_is_one_address_a_line_with_comments(tmp_path):
    lists(tmp_path, blogs="# feeds\n\nhttps://one.example/feed  # a note\n", youtube="UC123_-abc\n")

    assert read_list(tmp_path, "blog") == ["https://one.example/feed"]
    assert read_list(tmp_path, "youtube") == [
        "https://www.youtube.com/feeds/videos.xml?channel_id=UC123_-abc"
    ]


@pytest.mark.parametrize("line", ["ftp://one.example/feed", "one.example", "../x y"])
def test_a_line_that_is_no_feed_address_is_refused(tmp_path, line):
    lists(tmp_path, blogs=line)

    with pytest.raises(Refused, match="line 1"):
        read_list(tmp_path, "blog")


async def test_a_list_the_owner_has_not_approved_is_refused(tmp_path):
    queue = Queue()
    lists(tmp_path, blogs=DRAFT)

    with pytest.raises(Refused, match="DRAFT"):
        await seed(tmp_path, ["blog"], queue, ask=lambda _: "yes", say=print)

    assert queue.jobs == []


async def test_nothing_is_queued_without_a_yes(tmp_path):
    queue, said = Queue(), []
    lists(tmp_path, blogs="https://one.example/feed\n")

    with pytest.raises(Refused, match="yes"):
        await seed(tmp_path, ["blog"], queue, ask=lambda _: "y", say=said.append)

    assert queue.jobs == [] and "1 feeds, at most 4 model calls" in " ".join(said)


async def test_each_feed_is_queued_once_a_day(tmp_path):
    queue, said = Queue(), []
    lists(
        tmp_path,
        blogs="https://one.example/feed\nhttps://one.example/feed\n",
        podcasts="https://two.example/f\n",
    )

    await seed(tmp_path, ["blog", "podcast"], queue, ask=lambda _: "yes", say=said.append)
    await seed(tmp_path, ["blog", "podcast"], queue, ask=lambda _: "yes", say=said.append)

    assert [(name, args) for name, args, _ in queue.jobs] == [
        ("ingest_feed", ("https://one.example/feed", "blog")),
        ("ingest_feed", ("https://two.example/f", "podcast")),
    ]
    assert said[-1] == "queued 0 jobs"


async def test_pages_are_queued_five_to_a_job_and_one_site_to_a_job(tmp_path):
    queue, said = Queue(), []
    one = [f"https://one.example/{n}" for n in range(6)]
    lists(tmp_path, pages="\n".join([*one, "https://two.example/a  # course | A title"]))

    await seed(tmp_path, ["page"], queue, ask=lambda _: "yes", say=said.append)
    await seed(tmp_path, ["page"], queue, ask=lambda _: "yes", say=said.append)

    assert [(name, args) for name, args, _ in queue.jobs] == [
        ("ingest_pages", (one[:5],)),
        ("ingest_pages", (one[5:],)),
        ("ingest_pages", (["https://two.example/a"],)),
    ]
    assert "7 pages, at most 3 model calls" in said
    assert said[-1] == "queued 0 jobs"


async def test_cards_to_redo_are_queued_five_to_a_job_and_one_site_to_a_job():
    queue, said = Queue(), []
    cards = [*((f"a{n}", "one.example") for n in range(6)), ("b", "two.example")]

    with pytest.raises(Refused, match="yes"):
        await recard(cards, queue, ask=lambda _: "no", say=said.append)
    assert queue.jobs == []

    await recard(cards, queue, ask=lambda _: "yes", say=said.append)

    assert [(name, args) for name, args, _ in queue.jobs] == [
        ("recard_cards", (["a0", "a1", "a2", "a3", "a4"],)),
        ("recard_cards", (["a5"],)),
        ("recard_cards", (["b"],)),
    ]
    assert "7 cards, at most 3 model calls" in said and said[-1] == "queued 3 jobs"


async def test_a_card_on_a_host_anybody_publishes_on_is_queued_alone():
    queue, said = Queue(), []

    await recard([("a", "github.com"), ("b", "github.com")], queue, ask=lambda _: "yes", say=said.append)

    assert [args for _, args, _ in queue.jobs] == [(["a"],), (["b"],)]
    assert "2 cards, at most 2 model calls" in said


class Store:
    def __init__(self) -> None:
        self.paced: list[int] = []

    async def set(self, key, value, nx, px):
        self.paced.append(px)
        return True


class Model:
    def __init__(self) -> None:
        self.calls = 0

    async def complete(self, node, system, user, **_):
        self.calls += 1
        return "reply"


GEMINI = LLMQuota(rpm=10, rpd=100, tpm=250_000, tpd=None)


async def test_cards_keep_the_pace():
    model, store = Model(), Store()

    assert await CardBudget(model, store, GEMINI).complete("card", "s", "u") == "reply"

    assert store.paced == [6000] and model.calls == 1  # ten a minute; the day's share is the pool's


@pytest.mark.parametrize("quota", [None, LLMQuota(rpm=None, rpd=None, tpm=None, tpd=None)])
async def test_without_measured_limits_no_card_call_is_made(quota):
    model = Model()

    with pytest.raises(ProviderError) as refused:
        await CardBudget(model, Store(), quota).complete("card", "s", "u")

    assert refused.value.kind == "config" and model.calls == 0


def test_a_trailing_dot_does_not_hide_a_host_anybody_publishes_on():
    pages = [("a", "github.com."), ("b", "github.com.")]

    assert list(by_call(pages, lambda page: page[1])) == [[pages[0]], [pages[1]]]
