"""The ledger of calls to language models and other providers: what was spent, never what was asked."""

from alembic import op

revision = "0004"
down_revision = "0003"

STATEMENTS = (
    """
    CREATE TABLE llm_calls (
      id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
      run_id uuid REFERENCES runs(id) ON DELETE SET NULL,
      principal_id uuid REFERENCES principals(id) ON DELETE SET NULL,  -- a deleted session leaves no link
      node text NOT NULL,
      provider text NOT NULL,
      model text NOT NULL,
      tier text NOT NULL,
      tokens_in int,
      tokens_out int,
      latency_ms int,
      ttft_ms int,
      cache text CHECK (cache IN ('none','l1','l2','prefix','single_flight')),
      status text NOT NULL,
      shadow_cost_usd numeric(12,6),
      created_at timestamptz NOT NULL DEFAULT now()
    )
    """,
    "CREATE INDEX llm_calls_created_idx ON llm_calls (created_at)",
    "CREATE INDEX llm_calls_principal_idx ON llm_calls (principal_id, created_at)",
    """
    CREATE TABLE provider_calls (
      id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
      provider text NOT NULL,
      endpoint text NOT NULL,
      status int,
      latency_ms int,
      units int NOT NULL DEFAULT 1,
      created_at timestamptz NOT NULL DEFAULT now()
    )
    """,
    "CREATE INDEX provider_calls_provider_idx ON provider_calls (provider, created_at)",
    # append only for the application; it reads provider_calls to know what the month has already cost
    "REVOKE SELECT, UPDATE, DELETE ON llm_calls FROM anv_app",
    "REVOKE UPDATE, DELETE ON provider_calls FROM anv_app",
)


def upgrade() -> None:
    for statement in STATEMENTS:
        op.execute(statement)


def downgrade() -> None:
    raise NotImplementedError("forward-only")
