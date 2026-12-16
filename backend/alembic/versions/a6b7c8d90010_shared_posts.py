"""Store personal link inbox entries by workspace and canonical post ID."""
from alembic import op
import sqlalchemy as sa

revision = "a6b7c8d90010"
down_revision = "f5a6b7c80009"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("shared_posts", sa.Column("owner_scope", sa.String(), primary_key=True),
                    sa.Column("post_id", sa.String(20), primary_key=True),
                    sa.Column("topic", sa.String(80), nullable=False),
                    sa.Column("created_at", sa.Float(), nullable=False),
                    sa.Column("dismissed", sa.Boolean(), nullable=False))
    op.create_index("ix_shared_post_inbox", "shared_posts", ["owner_scope", "dismissed", "created_at"])


def downgrade():
    op.drop_table("shared_posts")
