"""Migrations stay expand-only, so that a rollback runs the older image on the newer schema.

After 0011 nothing is dropped, renamed or newly required, unless `# contract:` says why no running image minds:
a Python comment on a line of the call or the SQL string, or `-- # contract:` inside the SQL.
"""

import ast
import re
from pathlib import Path

import pytest

VERSIONS = Path(__file__).parents[2] / "migrations" / "versions"
EXEMPT_UP_TO = 11  # applied before there was any image to go back to


# these migrations are SQL in strings, so the SQL is read as well as the Alembic calls
_GONE = re.compile(
    r"\bDROP\s+(?!CONSTRAINT\b|INDEX\b|NOT\s+NULL\b)|\bRENAME\b|\bSET\s+NOT\s+NULL\b", re.IGNORECASE
)
_ADDS = re.compile(r"ADD\s+(?!CONSTRAINT\b|CHECK\b|UNIQUE\b|PRIMARY\b|FOREIGN\b)", re.IGNORECASE)


def _breaking_sql(sql: str) -> bool:
    sql = re.sub(r"--[^\n]*|/\*.*?\*/", " ", sql, flags=re.DOTALL)
    required = (
        _ADDS.match(clause)
        and re.search(r"\bNOT\s+NULL\b", clause, re.IGNORECASE)
        and not re.search(r"\b(DEFAULT|GENERATED)\b", clause, re.IGNORECASE)
        for clause in re.split(r";|(?=\bADD\b)", sql, flags=re.IGNORECASE)
    )
    return bool(_GONE.search(sql)) or any(required)


def _breaking_call(name: str, call: ast.Call) -> bool:
    def required(node: ast.Call) -> bool:
        return any(k.arg == "nullable" and ast.unparse(k.value) == "False" for k in node.keywords)

    if name.startswith(("drop_", "rename_")):
        return True
    if name == "alter_column":
        return required(call) or any(k.arg == "new_column_name" for k in call.keywords)
    return name == "add_column" and any(
        required(node) and not any(k.arg == "server_default" for k in node.keywords)
        for node in ast.walk(call)
        if isinstance(node, ast.Call)
    )


def offences(source: str) -> list[int]:
    """The lines of a migration that the image before it could trip on."""
    tree = ast.parse(source)
    tree.body = [node for node in tree.body if getattr(node, "name", "") != "downgrade"]
    bare = {id(node.value) for node in ast.walk(tree) if isinstance(node, ast.Expr)}  # docstrings
    lines = source.splitlines()
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            breaking = _breaking_call(node.func.attr, node)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in bare:
            breaking = _breaking_sql(node.value)
        else:
            continue
        if breaking and not any("# contract:" in line for line in lines[node.lineno - 1 : node.end_lineno]):
            found.append(node.lineno)
    return sorted(found)


def check(directory: Path) -> list[str]:
    return [
        f"{path.name}:{line}"
        for path in sorted(directory.glob("*.py"))
        if int(path.name[:4]) > EXEMPT_UP_TO
        for line in offences(path.read_text(encoding="utf-8"))
    ]


def upgrade(body: str) -> str:
    return f'"""A fixture."""\n\n\ndef upgrade() -> None:\n    {body}\n'


@pytest.mark.parametrize(
    "body",
    [
        'op.drop_column("cards", "gist")',
        'op.drop_table("cards")',
        'batch_op.drop_column("gist")',
        'op.rename_table("cards", "pages")',
        'op.add_column("cards", sa.Column("rank", sa.Integer(), nullable=False))',
        'op.alter_column("cards", "gist", nullable=False)',
        'op.alter_column("cards", "gist", new_column_name="summary")',
        'op.execute("DROP TABLE cards")',
        'op.execute("ALTER TABLE cards DROP COLUMN gist")',
        'op.execute("ALTER TABLE cards DROP gist")',
        'op.execute("alter table cards rename column gist to summary")',
        'op.execute("ALTER TABLE cards ALTER COLUMN gist SET NOT NULL")',
        'op.execute("ALTER TABLE cards ADD COLUMN rank int NOT NULL")',
        'op.execute("ALTER TABLE cards ADD rank int NOT NULL, ADD seen int NOT NULL DEFAULT 0")',
    ],
)
def test_what_an_older_image_would_trip_on_is_refused(body):
    assert offences(upgrade(body)) == [5]


def test_the_sql_the_migrations_keep_in_a_tuple_is_read_too():
    source = 'STATEMENTS = (\n    """\n    ALTER TABLE cards\n        DROP COLUMN gist\n    """,\n)\n'

    assert offences(source) == [2]


@pytest.mark.parametrize(
    "body",
    [
        'op.add_column("cards", sa.Column("rank", sa.Integer()))',
        'op.add_column("cards", sa.Column("rank", sa.Integer(), nullable=False, server_default="0"))',
        'op.create_table("pages", sa.Column("url", sa.Text(), nullable=False))',
        'op.execute("CREATE TABLE pages (url text NOT NULL)")',
        'op.execute("ALTER TABLE cards ADD COLUMN rank int NOT NULL DEFAULT 0")',
        'op.execute("ALTER TABLE cards ADD CONSTRAINT kept CHECK (gist IS NOT NULL)")',
        'op.execute("ALTER TABLE cards DROP CONSTRAINT IF EXISTS kept, ALTER COLUMN gist DROP NOT NULL")',
        'op.execute("DROP INDEX cards_gist")',
        'op.execute("SELECT 1 -- we never DROP TABLE here")',
    ],
)
def test_what_an_older_image_does_not_notice_passes(body):
    assert offences(upgrade(body)) == []


@pytest.mark.parametrize(
    "body",
    [
        'op.drop_column("cards", "gist")  # contract: no image since 0012 reads it',
        'op.drop_column(\n        "cards", "gist"\n    )  # contract: unused',
        'op.execute("""\n        DROP TABLE cards\n    """)  # contract: unused',
        'op.execute("""\n        DROP TABLE cards  -- # contract: unused\n    """)',
    ],
)
def test_a_stated_contract_step_passes(body):
    assert offences(upgrade(body)) == []


def test_going_down_and_describing_are_not_steps():
    source = (
        '"""Drop nothing: RENAME is only a word here."""\n\n\n'
        'def downgrade() -> None:\n    op.drop_table("cards")\n'
    )

    assert offences(source) == []


def test_only_migrations_after_0011_are_held_to_it(tmp_path):
    for name in ("0011_old.py", "0012_new.py"):
        (tmp_path / name).write_text(upgrade('op.drop_column("cards", "gist")'), encoding="utf-8")

    assert check(tmp_path) == ["0012_new.py:5"]


def test_the_migrations_of_this_repository_are_expand_only():
    assert len(list(VERSIONS.glob("*.py"))) >= EXEMPT_UP_TO
    assert check(VERSIONS) == [], "an older image would break; add `# contract:` only if none can"
