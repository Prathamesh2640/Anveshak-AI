"""Principals, their owned data, usage and audit tables, with row-level security."""

from alembic import op

revision = "0001"
down_revision = None

TABLES = (
    """
    CREATE TABLE principals (
      id uuid PRIMARY KEY,
      kind text NOT NULL CHECK (kind IN ('session','key')),
      plan text NOT NULL DEFAULT 'anon' CHECK (plan IN ('anon','keyed')),
      limit_overrides jsonb,
      trust_score int NOT NULL DEFAULT 0,
      banned_until timestamptz,
      user_id uuid,
      created_at timestamptz NOT NULL DEFAULT now(),
      last_seen_at timestamptz NOT NULL DEFAULT now(),
      expires_at timestamptz NOT NULL
    )
    """,
    "CREATE INDEX principals_expiry_idx ON principals (expires_at)",
    """
    CREATE TABLE api_keys (
      id uuid PRIMARY KEY REFERENCES principals(id) ON DELETE CASCADE,
      owner_sid uuid NOT NULL REFERENCES principals(id) ON DELETE CASCADE,
      name text NOT NULL,
      key_prefix text NOT NULL,
      key_hash bytea UNIQUE NOT NULL,
      created_at timestamptz NOT NULL DEFAULT now(),
      last_used_at timestamptz,
      revoked_at timestamptz
    )
    """,
    """
    CREATE TABLE plans (
      plan text PRIMARY KEY,
      limits jsonb NOT NULL,
      llm_weight int NOT NULL,
      updated_at timestamptz NOT NULL DEFAULT now()
    )
    """,
    """
    CREATE TABLE runs (
      id uuid PRIMARY KEY,
      principal_id uuid NOT NULL REFERENCES principals(id) ON DELETE CASCADE,
      thread_id uuid NOT NULL,
      mode text NOT NULL CHECK (mode IN ('discover','decide','trip','refine')),
      query_scrubbed text NOT NULL,
      language text,
      intent jsonb,
      assumptions jsonb,
      place_labels jsonb,  -- labels only, never coordinates
      state text CHECK (state IN ('FOUND','PARTIAL','NOT_FOUND','ERROR','CANCELLED')),
      degraded boolean NOT NULL DEFAULT false,
      manifest jsonb NOT NULL,
      stage_ms jsonb,
      created_at timestamptz NOT NULL DEFAULT now(),
      finished_at timestamptz
    )
    """,
    "CREATE INDEX runs_principal_idx ON runs (principal_id, created_at DESC)",
    "CREATE INDEX runs_created_idx ON runs (created_at)",
    """
    CREATE TABLE feedback (
      id uuid PRIMARY KEY,
      principal_id uuid NOT NULL REFERENCES principals(id) ON DELETE CASCADE,
      run_id uuid REFERENCES runs(id) ON DELETE CASCADE,
      card_id text,
      kind text NOT NULL CHECK (kind IN ('up','down','not_what_i_meant')),
      reason text,
      created_at timestamptz NOT NULL DEFAULT now()
    )
    """,
    """
    CREATE TABLE session_memory (
      principal_id uuid NOT NULL REFERENCES principals(id) ON DELETE CASCADE,
      key text NOT NULL,
      value jsonb NOT NULL,
      updated_at timestamptz NOT NULL DEFAULT now(),
      PRIMARY KEY (principal_id, key)
    )
    """,
    """
    CREATE TABLE usage_daily (
      principal_id uuid NOT NULL REFERENCES principals(id) ON DELETE CASCADE,
      day date NOT NULL,
      searches int NOT NULL DEFAULT 0,
      trips int NOT NULL DEFAULT 0,
      llm_units int NOT NULL DEFAULT 0,
      tokens bigint NOT NULL DEFAULT 0,
      cache_hits int NOT NULL DEFAULT 0,
      PRIMARY KEY (principal_id, day)
    )
    """,
    """
    CREATE TABLE usage_daily_agg (
      day date NOT NULL,
      plan text NOT NULL,
      principals int NOT NULL,
      searches int NOT NULL,
      trips int NOT NULL,
      llm_units int NOT NULL,
      tokens bigint NOT NULL,
      cache_hits int NOT NULL,
      PRIMARY KEY (day, plan)
    )
    """,
    """
    CREATE TABLE audit_log (
      id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
      actor text NOT NULL,
      event text NOT NULL,
      target text,
      meta jsonb,
      created_at timestamptz NOT NULL DEFAULT now()
    )
    """,
    """
    CREATE TABLE flags (
      key text PRIMARY KEY,
      value jsonb NOT NULL,
      updated_at timestamptz NOT NULL DEFAULT now()
    )
    """,
)

# nullif: after a transaction that set it, the setting reads as '' and ''::uuid raises instead of matching nothing
_OWNER = "principal_id = nullif(current_setting('app.principal', true), '')::uuid"
ISOLATED = ("runs", "feedback", "session_memory", "usage_daily")


def upgrade() -> None:
    for statement in TABLES:  # one statement per call: asyncpg accepts no more
        op.execute(statement)
    for table in ISOLATED:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(f"CREATE POLICY owner_only ON {table} USING ({_OWNER}) WITH CHECK ({_OWNER})")
    # default privileges would otherwise let the application rewrite the migration history
    op.execute("REVOKE ALL ON alembic_version FROM anv_app, anv_maint")


def downgrade() -> None:
    raise NotImplementedError("forward-only baseline")
