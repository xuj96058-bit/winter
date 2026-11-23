"""Store immutable IMF DataMapper series snapshots."""
from alembic import op

revision = '0029_crawler_imf'
down_revision = '0028_crawler_sec'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE crawler_imf_series (
            snapshot_id uuid PRIMARY KEY,
            indicator text NOT NULL,
            country text NOT NULL,
            dataset_vintage text NOT NULL,
            payload jsonb NOT NULL,
            source_url text NOT NULL,
            source_sha256 text NOT NULL,
            first_seen_at timestamptz NOT NULL
        );
        CREATE INDEX ix_crawler_imf_series_latest
            ON crawler_imf_series (indicator,country,first_seen_at DESC,snapshot_id);
    """)


def downgrade():
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM crawler_imf_series) THEN
                RAISE EXCEPTION 'Export collected IMF data before downgrading this migration';
            END IF;
        END $$;
        DROP TABLE crawler_imf_series;
    """)
