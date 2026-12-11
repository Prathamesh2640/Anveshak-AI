"""The application may add to what a provider has cost, never subtract from it or backdate it."""

from alembic import op

revision = "0005"
down_revision = "0004"

STATEMENTS = (
    "ALTER TABLE provider_calls ADD CONSTRAINT provider_calls_units_check CHECK (units >= 0)",
    "REVOKE INSERT ON provider_calls FROM anv_app",
    "GRANT INSERT (provider, endpoint, status, latency_ms, units) ON provider_calls TO anv_app",
)


def upgrade() -> None:
    for statement in STATEMENTS:
        op.execute(statement)


def downgrade() -> None:
    raise NotImplementedError("forward-only")
