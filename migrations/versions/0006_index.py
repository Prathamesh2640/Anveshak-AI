"""Cards and their evidence, the results of a run, and the topics people asked for that we lack."""

from alembic import op

revision = "0006"
down_revision = "0005"

_OWNER = "principal_id = nullif(current_setting('app.principal', true), '')::uuid"

STATEMENTS = (
    """
    CREATE TABLE cards (
      id text PRIMARY KEY,
      canonical_url text UNIQUE NOT NULL,
      url text NOT NULL,
      source text NOT NULL,
      type text NOT NULL CHECK (type IN ('article','video','podcast','paper','docs','thread')),
      title text NOT NULL,
      gist text NOT NULL,
      audience_level text CHECK (audience_level IN ('beginner','intermediate','advanced')),
      topics text[] NOT NULL DEFAULT '{}',
      duration_min int,
      published date,
      language text,
      evidence_basis text NOT NULL
        CHECK (evidence_basis IN ('full_text','transcript','show_notes','metadata_only')),
      spam_score real NOT NULL DEFAULT 0,
      injection_suspect boolean NOT NULL DEFAULT false,
      pipeline_version text NOT NULL,
      source_adapter text NOT NULL,
      fetched_at timestamptz NOT NULL,
      expires_at timestamptz NOT NULL,
      fts tsvector,
      embedding halfvec(384),
      embedding_version text
    )
    """,
    # array_to_string is only "stable", which a generated column refuses, so a trigger keeps fts
    """
    CREATE FUNCTION cards_fts() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      NEW.fts := to_tsvector('simple', NEW.title || ' ' || NEW.gist || ' ' || array_to_string(NEW.topics, ' '));
      RETURN NEW;
    END $$
    """,
    "CREATE TRIGGER cards_fts BEFORE INSERT OR UPDATE ON cards FOR EACH ROW EXECUTE FUNCTION cards_fts()",
    "CREATE INDEX cards_fts_idx ON cards USING gin (fts)",
    "CREATE INDEX cards_hnsw_idx ON cards USING hnsw (embedding halfvec_cosine_ops) WITH (m = 16, ef_construction = 64)",
    "CREATE INDEX cards_filter_idx ON cards (type, language, published)",
    "CREATE INDEX cards_expiry_idx ON cards (expires_at)",
    """
    CREATE TABLE chunks (
      id text PRIMARY KEY,
      card_id text NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
      ord int NOT NULL,
      text text NOT NULL,
      start_sec int,
      page int,
      expires_at timestamptz NOT NULL
    )
    """,
    "CREATE INDEX chunks_card_idx ON chunks (card_id, ord)",
    """
    CREATE TABLE run_results (
      run_id uuid NOT NULL,
      principal_id uuid NOT NULL REFERENCES principals(id) ON DELETE CASCADE,
      card_id text NOT NULL REFERENCES cards(id),
      rank int NOT NULL,
      relevance real NOT NULL,
      why_matched text,
      summary jsonb,
      starred boolean NOT NULL DEFAULT false,
      PRIMARY KEY (run_id, card_id),
      CONSTRAINT run_results_run_owner_fkey
        FOREIGN KEY (run_id, principal_id) REFERENCES runs (id, principal_id) ON DELETE CASCADE
    )
    """,
    "ALTER TABLE run_results ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE run_results FORCE ROW LEVEL SECURITY",
    f"CREATE POLICY owner_only ON run_results USING ({_OWNER}) WITH CHECK ({_OWNER})",
    """
    CREATE TABLE index_requests (
      topic_hash text PRIMARY KEY,
      topic_scrubbed text NOT NULL,
      hits int NOT NULL DEFAULT 1,
      first_seen timestamptz NOT NULL DEFAULT now(),
      last_seen timestamptz NOT NULL DEFAULT now()
    )
    """,
    "REVOKE DELETE ON cards FROM anv_app",  # tombstones and purges are not the request path's
    "REVOKE UPDATE, DELETE ON run_results FROM anv_app",
    "REVOKE DELETE ON runs FROM anv_app",  # runs go with their principal only
    # a topic can be added and counted again; reading the words is for maintenance
    "REVOKE SELECT, UPDATE, DELETE ON index_requests FROM anv_app",
    "GRANT SELECT (topic_hash, hits) ON index_requests TO anv_app",
    "GRANT UPDATE (hits, last_seen) ON index_requests TO anv_app",
)


def upgrade() -> None:
    for statement in STATEMENTS:
        op.execute(statement)


def downgrade() -> None:
    raise NotImplementedError("forward-only")
