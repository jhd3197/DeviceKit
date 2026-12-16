"""Save the ordered items in each feed digest."""
from alembic import op
import sqlalchemy as sa

revision = "f1a2b3c40015"
down_revision = "e0f1a2b30014"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("feed_digests",
        sa.Column("source_id", sa.String(), sa.ForeignKey("feed_connections.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("item_keys", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.Float(), nullable=False))
    op.create_index("ix_feed_digests_source_time", "feed_digests", ["source_id", "created_at"])


def downgrade():
    op.drop_table("feed_digests")
