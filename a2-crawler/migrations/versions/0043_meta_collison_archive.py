"""Register the dated Meta–Patrick Collison interview archive."""
from alembic import op

revision = '0043_meta_collison_archive'
down_revision = '0042_crawler_13f_holdings'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("INSERT INTO crawler_alert_sources (source) VALUES ('meta_collison_interview')")


def downgrade():
    op.execute("""
        DO $$ BEGIN
          IF EXISTS (SELECT 1 FROM crawler_alerts WHERE source='meta_collison_interview') THEN
            RAISE EXCEPTION 'Export interview archive before downgrading';
          END IF;
        END $$;
        DELETE FROM crawler_alert_checks WHERE source='meta_collison_interview';
        DELETE FROM crawler_alert_sources WHERE source='meta_collison_interview';
    """)
