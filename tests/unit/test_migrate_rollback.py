"""Putting an older image back must not fail on a database a newer one has migrated (release.yml rollback)."""

import asyncio
import runpy
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.config import Config
from alembic.runtime.environment import EnvironmentContext
from alembic.script import ScriptDirectory

ROOT = Path(__file__).parents[2]


def upgrade(revision: str, monkeypatch: pytest.MonkeyPatch) -> str | None:
    """`alembic upgrade head` through migrations/env.py, on a database that says it is at `revision`.

    Only for a revision with nothing to run: the migrations themselves need Postgres (CI runs them)."""
    monkeypatch.setattr(asyncio, "run", lambda coroutine: coroutine.close())  # load env.py, connect nowhere
    config = Config(str(ROOT / "alembic.ini"))
    script = ScriptDirectory.from_config(config)
    with sa.create_engine("sqlite://").connect() as connection:
        connection.execute(sa.text("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)"))
        connection.execute(sa.text("INSERT INTO alembic_version VALUES (:r)"), {"r": revision})
        connection.commit()
        steps = EnvironmentContext(config, script, fn=lambda at, _: script._upgrade_revs("head", at))
        with steps:
            runpy.run_path(str(ROOT / "migrations" / "env.py"))["_run"](connection)
        return connection.execute(sa.text("SELECT version_num FROM alembic_version")).scalar()


def test_a_database_newer_than_the_image_is_left_as_it_is(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert upgrade("9999_from_a_newer_image", monkeypatch) == "9999_from_a_newer_image"
    assert "newer than this image" in capsys.readouterr().out


def test_a_database_at_the_head_is_still_migrated_the_usual_way(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    head = ScriptDirectory.from_config(Config(str(ROOT / "alembic.ini"))).get_current_head()
    assert head is not None

    assert upgrade(head, monkeypatch) == head
    assert capsys.readouterr().out == ""
