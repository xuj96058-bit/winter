"""Register the reviewed broker disclosure lists."""
from alembic import op

revision = '0035_broker_disclosures'
down_revision = '0034_pxs_research_alerts'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""INSERT INTO crawler_alert_sources(source) VALUES
               ('guotai_haitong'),('tianfeng_securities'),('guosen_securities')""")


def downgrade():
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM crawler_alerts
                       WHERE source IN ('guotai_haitong','tianfeng_securities','guosen_securities')) THEN
                RAISE EXCEPTION 'Export broker disclosures before downgrading';
            END IF;
        END $$;
        DELETE FROM crawler_alert_checks
          WHERE source IN ('guotai_haitong','tianfeng_securities','guosen_securities');
        DELETE FROM crawler_alert_sources
          WHERE source IN ('guotai_haitong','tianfeng_securities','guosen_securities');
    """)
