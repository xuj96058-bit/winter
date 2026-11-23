"""Save as-filed 13F information tables independently of filing metadata."""
from alembic import op

revision = '0042_crawler_13f_holdings'
down_revision = '0041_catalog_public_indexes'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE crawler_13f_holdings (
            cik integer NOT NULL,
            accession text NOT NULL,
            period date NOT NULL,
            cover_url text NOT NULL,
            source_url text NOT NULL,
            first_seen_at timestamptz NOT NULL,
            sha256 text NOT NULL,
            reported_value_usd numeric(19,0) NOT NULL,
            value_total_matches boolean NOT NULL,
            confidential_omitted boolean NOT NULL,
            rows jsonb NOT NULL CHECK (jsonb_typeof(rows)='array'),
            PRIMARY KEY (cik,accession),
            FOREIGN KEY (cik,accession) REFERENCES crawler_sec_filings (cik,accession)
        )
    """)


def downgrade():
    op.execute("""
        DO $$ BEGIN
          IF EXISTS (SELECT 1 FROM crawler_13f_holdings) THEN
            RAISE EXCEPTION 'Export holdings data before downgrading';
          END IF;
        END $$;
        DROP TABLE crawler_13f_holdings;
    """)
