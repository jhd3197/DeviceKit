"""Store versioned, data-only template packages reviewed for a local workspace."""
from alembic import op
import sqlalchemy as sa

revision = "3b4c5d6e0025"
down_revision = "2a3b4c5d0024"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("workflow_template_packages",
        sa.Column("owner_scope", sa.String(), primary_key=True),
        sa.Column("source", sa.String(), primary_key=True),
        sa.Column("slug", sa.String(), primary_key=True),
        sa.Column("release", sa.Integer(), primary_key=True),
        sa.Column("checksum", sa.String(), nullable=False),
        sa.Column("summary", sa.JSON(), nullable=False),
        sa.Column("bundle", sa.JSON(), nullable=False),
        sa.Column("added_at", sa.Float(), nullable=False))


def downgrade():
    op.drop_table("workflow_template_packages")
