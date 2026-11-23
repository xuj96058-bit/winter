"""Store bounded timing evidence and register the MacroVoices feed."""
from alembic import op

revision = '0032_alert_observation'
down_revision = '0031_alert_body_source'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    INSERT INTO crawler_alert_sources(source) VALUES ('macrovoices');
    CREATE TABLE crawler_alert_checks (
        source text NOT NULL REFERENCES crawler_alert_sources,
        checked_at timestamptz NOT NULL,
        outcome text NOT NULL,
        elapsed_ms double precision,
        gap_seconds double precision,
        PRIMARY KEY (source,checked_at)
    );
    """)


def downgrade():
    op.execute("""
    DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM crawler_alerts WHERE source='macrovoices') THEN
            RAISE EXCEPTION 'Export MacroVoices records before downgrade';
        END IF;
    END $$;
    DROP TABLE crawler_alert_checks;
    DELETE FROM crawler_alert_sources WHERE source='macrovoices';
    """)
