"""Stage explicit local files and incoming items for workspace-owned source collectors."""
from alembic import op
import sqlalchemy as sa

revision = "f708192a0021"
down_revision = "e6f708190020"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("source_intakes",
        sa.Column("source_id", sa.String(), sa.ForeignKey("feed_connections.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("key_hash", sa.String()), sa.Column("key_expires_at", sa.Float()),
        sa.Column("key_generation", sa.Integer(), nullable=False), sa.Column("window_start", sa.Float()),
        sa.Column("window_count", sa.Integer(), nullable=False))
    op.create_table("source_pending_items",
        sa.Column("source_id", sa.String(), sa.ForeignKey("feed_connections.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("item_key", sa.String(), primary_key=True), sa.Column("title", sa.String(), nullable=False),
        sa.Column("url", sa.String()), sa.Column("published_at", sa.Float()), sa.Column("received_at", sa.Float(), nullable=False))
    op.create_index("ix_source_pending_time", "source_pending_items", ["source_id", "received_at", "item_key"])
    # Preserve the historical audit event while removing credentials embedded in the old URL.
    op.execute("UPDATE audit_log SET action = 'POST /hooks/[redacted]' WHERE action LIKE 'POST /hooks/%' OR action LIKE 'POST /api/v1/hooks/%'")


def downgrade():
    op.drop_table("source_pending_items")
    op.drop_table("source_intakes")
