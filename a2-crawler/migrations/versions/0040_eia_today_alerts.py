"""Register the official EIA Today in Energy RSS collector."""
from alembic import op

revision = '0040_eia_today_alerts'
down_revision = '0039_macro_roundup'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("INSERT INTO crawler_alert_sources(source) VALUES ('eia_today')")


def downgrade():
    op.execute("""
        DO $$ BEGIN
          IF EXISTS (SELECT 1 FROM crawler_alerts WHERE source = 'eia_today') THEN
            RAISE EXCEPTION 'Export EIA notices before downgrading';
          END IF;
        END $$;
        DELETE FROM crawler_alert_checks WHERE source = 'eia_today';
        DELETE FROM crawler_alert_sources WHERE source = 'eia_today';
    """)
