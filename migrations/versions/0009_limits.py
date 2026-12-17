"""Plan limits, the kill switches, and an append-only log of abuse events."""

from alembic import op

revision = "0009"
down_revision = "0008"

STATEMENTS = (
    """
    INSERT INTO plans (plan, limits, llm_weight) VALUES
      ('anon',  '{"searches_per_min": 4,  "searches_per_day": 20,  "live_web_per_day": 2,
                  "streams": 1, "max_results": 5}', 1),
      ('keyed', '{"searches_per_min": 10, "searches_per_day": 100, "live_web_per_day": 10,
                  "streams": 2, "max_results": 10}', 1)
      ON CONFLICT (plan) DO NOTHING
    """,
    """
    INSERT INTO flags (key, value) VALUES ('read_only', 'false'), ('disable_live_web', 'false'),
      ('disable_trip', 'false'), ('maintenance', 'false'), ('strict_limits', 'false')
      ON CONFLICT (key) DO NOTHING
    """,
    """
    CREATE TABLE abuse_events (
      id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
      principal_id uuid,
      ip_hash bytea,
      kind text NOT NULL,
      points int NOT NULL,
      action text,
      created_at timestamptz NOT NULL DEFAULT now())
    """,
    "CREATE INDEX abuse_events_created_idx ON abuse_events (created_at)",
    "REVOKE SELECT, UPDATE, DELETE ON abuse_events FROM anv_app",  # append only
    "CREATE INDEX feedback_owner_run_idx ON feedback (principal_id, run_id)",
)


def upgrade() -> None:
    for statement in STATEMENTS:
        op.execute(statement)


def downgrade() -> None:
    raise NotImplementedError("forward-only")
