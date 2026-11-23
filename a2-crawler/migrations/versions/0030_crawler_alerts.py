"""Durable A2 notices independent of article downloads."""
from alembic import op

revision = '0030_crawler_alerts'
down_revision = '0029_crawler_imf'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    CREATE TABLE crawler_alert_sources (
        source text PRIMARY KEY, last_ok_at timestamptz, next_at timestamptz,
        failures integer NOT NULL DEFAULT 0, last_outcome text NOT NULL DEFAULT 'not_checked'
    );
    INSERT INTO crawler_alert_sources(source)
        VALUES ('fed_policy'),('ecb_press'),('hkma_en'),('hkma_zh'),('fraunhofer_ipt');
    CREATE TABLE crawler_alerts (
        notice_id uuid PRIMARY KEY, source text NOT NULL REFERENCES crawler_alert_sources,
        language text NOT NULL, release_key text, title text NOT NULL, url text NOT NULL,
        published_at timestamptz, page_date date, precision text NOT NULL,
        first_seen_at timestamptz NOT NULL, previous_check_at timestamptz,
        sample_kind text NOT NULL CHECK (sample_kind IN ('baseline','catchup','live')),
        feed_sha256 text NOT NULL, body_status text NOT NULL,
        body_attempts integer NOT NULL DEFAULT 0, body_retry_at timestamptz,
        document_id uuid REFERENCES web_documents(document_id),
        UNIQUE(source,url), UNIQUE(source,release_key)
    );
    CREATE INDEX ix_crawler_alerts_recent ON crawler_alerts(first_seen_at DESC,notice_id);
    CREATE INDEX ix_crawler_alerts_pending ON crawler_alerts(source,first_seen_at)
        WHERE body_status='pending';
    CREATE TABLE crawler_alert_clock (
        singleton boolean PRIMARY KEY CHECK (singleton), epoch uuid NOT NULL,
        position bigint NOT NULL DEFAULT 0
    );
    INSERT INTO crawler_alert_clock(singleton,epoch) SELECT true,gen_random_uuid();
    CREATE TABLE crawler_alert_changes (
        position bigint PRIMARY KEY, notice_id uuid NOT NULL REFERENCES crawler_alerts,
        kind text NOT NULL, event jsonb NOT NULL
    );
    """)


def downgrade():
    op.execute("""
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM crawler_alerts) THEN
        RAISE EXCEPTION 'Export collected alerts before downgrading this migration';
      END IF;
    END $$;
    DROP TABLE crawler_alert_changes,crawler_alert_clock,crawler_alerts,crawler_alert_sources;
    """)
