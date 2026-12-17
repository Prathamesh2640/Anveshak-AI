"""What the card insert says, without a database; the same rules run against Postgres in the integration tests."""

from contextlib import asynccontextmanager
from dataclasses import replace
from typing import Any, cast

import pytest

from anveshak.core.cards.card import Source, make_cards
from anveshak.core.cards.store import store_cards
from anveshak.core.common.db import Database


class Recorder:
    def __init__(self) -> None:
        self.ran: list[tuple[str, Any]] = []

    @asynccontextmanager
    async def tx(self):
        yield self

    async def execute(self, statement, values=None):
        self.ran.append((str(statement), values))
        return self

    def first(self):
        return ("id",)


@pytest.mark.parametrize("suspect", [True, False])
async def test_the_mark_of_a_suspect_card_is_stored_and_never_taken_away(suspect):
    source = Source(
        "https://one.example/a", "blog", "rss", "A title", "About it.", [], "words", None, None, "en"
    )
    (card,) = await make_cards([source], None)
    database = Recorder()

    await store_cards(cast(Database, database), [replace(card, injection_suspect=suspect)], None, "v1")

    statement, values = next(ran for ran in database.ran if "INSERT INTO cards" in ran[0])
    columns = statement.split("INSERT INTO cards (")[1].split(")")[0]
    assert "injection_suspect" in columns and ":injection_suspect" in statement
    assert values["injection_suspect"] is suspect
    assert "injection_suspect = cards.injection_suspect OR EXCLUDED.injection_suspect" in statement
