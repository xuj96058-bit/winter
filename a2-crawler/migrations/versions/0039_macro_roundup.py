"""Register Macro Roundup and enable the reviewed ZeroHedge RSS endpoint."""
from alembic import op

revision = '0039_macro_roundup'
down_revision = '0038_zerohedge_rss'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("INSERT INTO crawler_alert_sources(source) VALUES ('macro_roundup')")
    op.execute("""
        UPDATE crawler_alert_sources
        SET next_at = NULL
        WHERE source = 'zerohedge_rss' AND last_ok_at IS NULL
          AND last_outcome IN ('invalid_robots_type', 'robots_html_response')
    """)


def downgrade():
    op.execute("""
        DO $$ BEGIN
          IF EXISTS (SELECT 1 FROM crawler_alerts WHERE source = 'macro_roundup') THEN
            RAISE EXCEPTION 'Export publisher records before downgrading';
          END IF;
        END $$;
        DELETE FROM crawler_alert_checks WHERE source = 'macro_roundup';
        DELETE FROM crawler_alert_sources WHERE source = 'macro_roundup';
    """)
