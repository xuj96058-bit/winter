"""Append-only SEC filing metadata and collector status."""
from alembic import op

revision = '0028_crawler_sec'
down_revision = '0027_source_navigation'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE crawler_sec_filings (
            position bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            cik integer NOT NULL,
            accession text NOT NULL,
            filed_on date NOT NULL,
            accepted_at timestamptz,
            form text NOT NULL,
            primary_url text NOT NULL,
            source_url text NOT NULL,
            source_sha256 text NOT NULL,
            first_seen_at timestamptz NOT NULL,
            UNIQUE(cik, accession)
        );
        CREATE INDEX ix_crawler_sec_cik_position ON crawler_sec_filings (cik, position);
        CREATE TABLE crawler_sec_runs (
            cik integer PRIMARY KEY,
            checked_at timestamptz NOT NULL,
            status text NOT NULL,
            detail jsonb NOT NULL
        );
        CREATE TABLE crawler_sec_schedule (
            singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
            next_at timestamptz NOT NULL,
            blocked_until timestamptz
        );
        INSERT INTO crawler_sec_schedule(next_at) VALUES ('-infinity');
    """)


def downgrade():
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM crawler_sec_filings) THEN
                RAISE EXCEPTION 'Export collected SEC data before downgrading this migration';
            END IF;
        END $$;
        DROP TABLE crawler_sec_schedule, crawler_sec_runs, crawler_sec_filings;
    """)
