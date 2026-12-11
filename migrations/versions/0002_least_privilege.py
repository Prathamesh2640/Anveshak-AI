"""Isolate principals and API keys, tie feedback to its run's owner, and narrow what the application may write."""

from alembic import op

revision = "0002"
down_revision = "0001"

_CURRENT = "nullif(current_setting('app.principal', true), '')::uuid"
POLICIES = {
    "principals": f"id = {_CURRENT}",
    "api_keys": f"owner_sid = {_CURRENT} OR id = {_CURRENT}",  # the session that made it, or the key itself
}

STATEMENTS = (
    # foreign keys are checked without row-level security, so the key itself has to carry the owner
    "ALTER TABLE runs ADD CONSTRAINT runs_owner_key UNIQUE (id, principal_id)",
    "ALTER TABLE feedback DROP CONSTRAINT feedback_run_id_fkey",
    """
    ALTER TABLE feedback ADD CONSTRAINT feedback_run_owner_fkey
      FOREIGN KEY (run_id, principal_id) REFERENCES runs (id, principal_id) ON DELETE CASCADE
    """,
    "REVOKE UPDATE, DELETE ON audit_log FROM anv_app",
    "REVOKE INSERT, UPDATE, DELETE ON plans, flags, usage_daily_agg FROM anv_app",
    # plan, bans and trust are not the request path's to change
    "REVOKE UPDATE ON principals FROM anv_app",
    "GRANT UPDATE (last_seen_at, expires_at) ON principals TO anv_app",
)


def upgrade() -> None:
    for statement in STATEMENTS:
        op.execute(statement)
    for table, rule in POLICIES.items():
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(f"CREATE POLICY owner_only ON {table} USING ({rule}) WITH CHECK ({rule})")


def downgrade() -> None:
    raise NotImplementedError("forward-only")
