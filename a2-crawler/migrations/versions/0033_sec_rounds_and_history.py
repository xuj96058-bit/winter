"""Keep SEC batch health separate from individual issuer results and label backfills."""
from alembic import op

revision = '0033_sec_rounds_and_history'
down_revision = '0032_alert_observation'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    ALTER TABLE crawler_sec_filings ADD COLUMN collection_kind text NOT NULL DEFAULT 'regular'
        CHECK (collection_kind IN ('regular','history'));
    CREATE TABLE crawler_sec_rounds (
        round_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        started_at timestamptz NOT NULL, finished_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        mode text NOT NULL CHECK (mode IN ('scheduled','manual','history')),
        status text NOT NULL, reason text, http_status integer,
        intended integer NOT NULL, checked integer NOT NULL, saved integer NOT NULL
    );
    CREATE INDEX ix_crawler_sec_rounds_recent ON crawler_sec_rounds (started_at DESC,round_id DESC);
    """)


def downgrade():
    op.execute("DROP TABLE crawler_sec_rounds; ALTER TABLE crawler_sec_filings DROP COLUMN collection_kind")
