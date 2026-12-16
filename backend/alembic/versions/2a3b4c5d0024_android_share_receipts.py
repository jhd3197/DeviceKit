"""Remember confirmed Android shares if the acknowledgment is interrupted."""
from alembic import op
import sqlalchemy as sa

revision = "2a3b4c5d0024"
down_revision = "192a3b4c0023"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("android_share_receipts", sa.Column("key_epoch", sa.String(), primary_key=True),
        sa.Column("item_id", sa.String(), primary_key=True), sa.Column("source_id", sa.String(), nullable=False),
        sa.Column("received_at", sa.Float(), nullable=False))


def downgrade():
    op.drop_table("android_share_receipts")
