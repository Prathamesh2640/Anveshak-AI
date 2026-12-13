"""The application may refresh a card and replace its evidence, not unflag one, rename it or edit a chunk."""

from alembic import op

revision = "0007"
down_revision = "0006"

# what ingesting a card again rewrites; its identity and what a scanner marked are not on the list
_REFRESHED = (
    "url, source, type, title, gist, audience_level, topics, duration_min, published, language, evidence_basis,"
    " pipeline_version, source_adapter, fetched_at, expires_at, embedding, embedding_version"
)

STATEMENTS = (
    "REVOKE UPDATE ON cards FROM anv_app",
    f"GRANT UPDATE ({_REFRESHED}) ON cards TO anv_app",
    "REVOKE UPDATE ON chunks FROM anv_app",
)


def upgrade() -> None:
    for statement in STATEMENTS:
        op.execute(statement)


def downgrade() -> None:
    raise NotImplementedError("forward-only")
