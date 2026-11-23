"""Register the ZeroHedge public RSS index."""
from alembic import op

revision = '0038_zerohedge_rss'
down_revision = '0037_publisher_indexes'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("INSERT INTO crawler_alert_sources(source) VALUES ('zerohedge_rss')")


def downgrade():
    op.execute("""
        DO $$ BEGIN
          IF EXISTS (SELECT 1 FROM crawler_alerts WHERE source = 'zerohedge_rss') THEN
            RAISE EXCEPTION 'Export publisher records before downgrading';
          END IF;
        END $$;
        DELETE FROM crawler_alert_checks WHERE source = 'zerohedge_rss';
        DELETE FROM crawler_alert_sources WHERE source = 'zerohedge_rss';
    """)
