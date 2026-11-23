"""Register publisher indexes for the INVESTAT catalog."""
from alembic import op

revision = '0041_catalog_public_indexes'
down_revision = '0040_eia_today_alerts'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""INSERT INTO crawler_alert_sources(source) VALUES
               ('allin_episodes'), ('a16z_show'), ('sohu_data_elements'), ('haver_economy'),
               ('gartner_newsroom'), ('bloomberg_odd_lots'), ('bloomberg_surveillance')""")


def downgrade():
    op.execute("""
        DO $$ BEGIN
          IF EXISTS (SELECT 1 FROM crawler_alerts WHERE source IN
                     ('allin_episodes', 'a16z_show', 'sohu_data_elements', 'haver_economy',
                      'gartner_newsroom', 'bloomberg_odd_lots', 'bloomberg_surveillance')) THEN
            RAISE EXCEPTION 'Export publisher records before downgrading';
          END IF;
        END $$;
        DELETE FROM crawler_alert_checks
        WHERE source IN ('allin_episodes', 'a16z_show', 'sohu_data_elements', 'haver_economy',
                         'gartner_newsroom', 'bloomberg_odd_lots', 'bloomberg_surveillance');
        DELETE FROM crawler_alert_sources
        WHERE source IN ('allin_episodes', 'a16z_show', 'sohu_data_elements', 'haver_economy',
                         'gartner_newsroom', 'bloomberg_odd_lots', 'bloomberg_surveillance');
    """)
