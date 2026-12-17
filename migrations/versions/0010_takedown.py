"""Taken-down pages stay out, a card's removal takes its results with it, and the result cache has a generation."""

from alembic import op

revision = "0010"
down_revision = "0009"

STATEMENTS = (
    # One key for every spelling of a page: https, no www., no default port, no trailing dot, no login in the
    # address, percent escapes in capitals. The path and query stay as they are: they name the page.
    r"""
    CREATE FUNCTION takedown_key(url text) RETURNS text LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
      SELECT COALESCE(
        (SELECT 'https://'
           || regexp_replace(regexp_replace(regexp_replace(regexp_replace(
                lower(m[1]), '^.*@', ''), ':(80|443)$', ''), '\.(:[0-9]+)?$', '\1'), '^www\.', '')
           || COALESCE((SELECT string_agg(CASE WHEN p[1] IS NOT NULL THEN upper(p[1]) ELSE p[2] END, '' ORDER BY n)
                          FROM regexp_matches(m[2], '(%[0-9a-fA-F]{2})|([^%]+|%)', 'g') WITH ORDINALITY AS t(p, n)), '')
         FROM (SELECT regexp_match(url, '^[a-zA-Z][a-zA-Z0-9+.-]*://([^/?#]*)(.*)$') AS m) AS parts
         WHERE m IS NOT NULL),
        url)
    $$
    """,
    """
    CREATE TABLE tombstones (
      canonical_url text PRIMARY KEY,
      reason text,
      created_at timestamptz NOT NULL DEFAULT now(),
      takedown_key text GENERATED ALWAYS AS (public.takedown_key(canonical_url)) STORED)
    """,
    "CREATE UNIQUE INDEX tombstones_key_idx ON tombstones (takedown_key)",
    "REVOKE INSERT, UPDATE, DELETE ON tombstones FROM anv_app",
    # one guard in the database, so ingestion and live lookups cannot bring a page back
    """
    CREATE FUNCTION cards_refuse_tombstoned() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF EXISTS (SELECT 1 FROM public.tombstones WHERE takedown_key = public.takedown_key(NEW.canonical_url)) THEN RETURN NULL; END IF;
      RETURN NEW;
    END $$
    """,
    """
    CREATE TRIGGER cards_refuse_tombstoned BEFORE INSERT ON cards
      FOR EACH ROW EXECUTE FUNCTION cards_refuse_tombstoned()
    """,
    "ALTER TABLE run_results DROP CONSTRAINT run_results_card_id_fkey",
    """
    ALTER TABLE run_results ADD CONSTRAINT run_results_card_id_fkey
      FOREIGN KEY (card_id) REFERENCES cards (id) ON DELETE CASCADE
    """,
    # the cascade looks up results by card; without this every removed card scans the table
    "CREATE INDEX run_results_card_idx ON run_results (card_id)",
    "INSERT INTO flags (key, value) VALUES ('cache_generation', '0') ON CONFLICT (key) DO NOTHING",
)


def upgrade() -> None:
    for statement in STATEMENTS:
        op.execute(statement)


def downgrade() -> None:
    raise NotImplementedError("forward-only")
