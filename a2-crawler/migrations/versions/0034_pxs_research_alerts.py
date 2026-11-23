"""Register the PXS public research link index."""
from alembic import op

revision = '0034_pxs_research_alerts'
down_revision = '0033_sec_rounds_and_history'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("INSERT INTO crawler_alert_sources(source) VALUES ('pxs_research')")


def downgrade():
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM crawler_alerts WHERE source='pxs_research') THEN
                RAISE EXCEPTION 'Export PXS research records before downgrading';
            END IF;
        END $$;
        DELETE FROM crawler_alert_checks WHERE source='pxs_research';
        DELETE FROM crawler_alert_sources WHERE source='pxs_research';
    """)
