"""Allow linked body snapshots for the Fed policy feed."""
from alembic import op

revision = '0031_alert_body_source'
down_revision = '0030_crawler_alerts'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TABLE web_documents DROP CONSTRAINT web_documents_source_key_check")
    op.execute("""ALTER TABLE web_documents ADD CONSTRAINT web_documents_source_key_check
                 CHECK (source_key IN ('fed','eia','treasury','fed_policy'))""")


def downgrade():
    op.execute("ALTER TABLE web_documents DROP CONSTRAINT web_documents_source_key_check")
    op.execute("""ALTER TABLE web_documents ADD CONSTRAINT web_documents_source_key_check
                 CHECK (source_key IN ('fed','eia','treasury'))""")
