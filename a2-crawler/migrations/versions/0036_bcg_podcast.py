"""Register the BCG publisher's public podcast feed."""
from alembic import op

revision = '0036_bcg_podcast'
down_revision = '0035_broker_disclosures'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("INSERT INTO crawler_alert_sources(source) VALUES ('bcg_podcast')")


def downgrade():
    op.execute("""
        DO $$ BEGIN
          IF EXISTS (SELECT 1 FROM crawler_alerts WHERE source='bcg_podcast') THEN
            RAISE EXCEPTION 'Export BCG records before downgrading';
          END IF;
        END $$;
        DELETE FROM crawler_alert_checks WHERE source='bcg_podcast';
        DELETE FROM crawler_alert_sources WHERE source='bcg_podcast';
    """)
