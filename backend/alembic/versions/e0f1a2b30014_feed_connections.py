"""Bind workspace feed sources to local credentials and deduplicate collected items."""
from alembic import op
import sqlalchemy as sa

revision = "e0f1a2b30014"
down_revision = "d9e0f1a20013"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("feed_connections",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("owner_scope", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("url", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("secret_id", sa.String()),
        sa.Column("max_age_hours", sa.Integer()),
        sa.Column("min_interval_minutes", sa.Integer(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("last_attempt_at", sa.Float()),
        sa.Column("last_success_at", sa.Float()),
        sa.Column("lease", sa.String()),
        sa.Column("lease_until", sa.Float()))
    op.create_index("ix_feed_connections_owner_scope", "feed_connections", ["owner_scope"])
    op.create_table("feed_articles",
        sa.Column("source_id", sa.String(), sa.ForeignKey("feed_connections.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("item_key", sa.String(), primary_key=True),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("url", sa.String()),
        sa.Column("published_at", sa.Float()),
        sa.Column("received_at", sa.Float(), nullable=False))
    op.create_index("ix_feed_articles_source_seen", "feed_articles", ["source_id", "received_at"])


def downgrade():
    op.drop_table("feed_articles")
    op.drop_table("feed_connections")
