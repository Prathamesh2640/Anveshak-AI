"""Close the application's remaining write paths into API keys, principals and the audit log."""

from alembic import op

revision = "0003"
down_revision = "0002"

_CURRENT = "nullif(current_setting('app.principal', true), '')::uuid"

STATEMENTS = (
    # nothing writes keys yet: the key feature brings its own write path, with its own checks
    "DROP POLICY owner_only ON api_keys",
    f"CREATE POLICY owner_reads ON api_keys FOR SELECT USING (owner_sid = {_CURRENT} OR id = {_CURRENT})",
    "REVOKE INSERT, UPDATE, DELETE ON api_keys FROM anv_app",
    # a new principal always starts with the default plan, trust and ban state
    "REVOKE INSERT ON principals FROM anv_app",
    "GRANT INSERT (id, kind, created_at, last_seen_at, expires_at) ON principals TO anv_app",
    # append only: the application has no reason to read it back
    "REVOKE SELECT ON audit_log FROM anv_app",
)


def upgrade() -> None:
    for statement in STATEMENTS:
        op.execute(statement)


def downgrade() -> None:
    raise NotImplementedError("forward-only")
