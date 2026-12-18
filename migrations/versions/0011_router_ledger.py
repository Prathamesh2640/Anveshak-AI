"""Link model calls to their run, record the route each took, and narrow what the application may write."""

from alembic import op

revision = "0011"
down_revision = "0010"

STATEMENTS = (
    # calls happen before the run's row exists; a deleted session's calls keep an id that finds nothing
    "ALTER TABLE llm_calls DROP CONSTRAINT llm_calls_run_id_fkey",
    "CREATE INDEX llm_calls_run_idx ON llm_calls (run_id) WHERE run_id IS NOT NULL",
    """
    ALTER TABLE llm_calls ADD COLUMN route text NOT NULL DEFAULT 'default'
      CHECK (route IN ('default','fallback','escalated'))
    """,
    """
    ALTER TABLE llm_calls ADD CONSTRAINT llm_calls_amounts_check CHECK (
      coalesce(tokens_in, 0) >= 0 AND coalesce(tokens_out, 0) >= 0
      AND coalesce(latency_ms, 0) >= 0 AND coalesce(shadow_cost_usd, 0) >= 0)
    """,
    "REVOKE INSERT ON llm_calls FROM anv_app",
    """
    GRANT INSERT (run_id, principal_id, node, provider, model, tier, tokens_in, tokens_out, latency_ms, ttft_ms,
      cache, status, shadow_cost_usd, route) ON llm_calls TO anv_app
    """,
    "REVOKE INSERT, UPDATE, DELETE ON usage_daily FROM anv_app",  # only the hourly rollup writes it
)


def upgrade() -> None:
    for statement in STATEMENTS:
        op.execute(statement)


def downgrade() -> None:
    raise NotImplementedError("forward-only")
