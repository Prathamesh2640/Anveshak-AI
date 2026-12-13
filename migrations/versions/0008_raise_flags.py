"""The application may mark a card as suspect when it reads it again, and may never take a mark away."""

from alembic import op

revision = "0008"
down_revision = "0007"

STATEMENTS = (
    """
    CREATE FUNCTION cards_keep_flags() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF current_user = 'anv_app' THEN
        NEW.injection_suspect := OLD.injection_suspect OR NEW.injection_suspect;
        NEW.spam_score := greatest(OLD.spam_score, NEW.spam_score);
      END IF;
      RETURN NEW;
    END $$
    """,
    "CREATE TRIGGER cards_keep_flags BEFORE UPDATE ON cards FOR EACH ROW EXECUTE FUNCTION cards_keep_flags()",
    "GRANT UPDATE (injection_suspect, spam_score) ON cards TO anv_app",
)


def upgrade() -> None:
    for statement in STATEMENTS:
        op.execute(statement)


def downgrade() -> None:
    raise NotImplementedError("forward-only")
