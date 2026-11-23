"""Register three original-publisher indexes."""
from alembic import op

revision = '0037_publisher_indexes'
down_revision = '0036_bcg_podcast'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""INSERT INTO crawler_alert_sources(source) VALUES
               ('mckinsey_podcast'),('rhodium_cim'),('kuveyt_portfoy')""")


def downgrade():
    op.execute("""
        DO $$ BEGIN
          IF EXISTS (SELECT 1 FROM crawler_alerts
                     WHERE source IN ('mckinsey_podcast','rhodium_cim','kuveyt_portfoy')) THEN
            RAISE EXCEPTION 'Export publisher records before downgrading';
          END IF;
        END $$;
        DELETE FROM crawler_alert_checks WHERE source IN ('mckinsey_podcast','rhodium_cim','kuveyt_portfoy');
        DELETE FROM crawler_alert_sources WHERE source IN ('mckinsey_podcast','rhodium_cim','kuveyt_portfoy');
    """)
