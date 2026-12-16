"""Persist reviewed run proposals separately from worker and phone reservations."""
from alembic import op
import sqlalchemy as sa

revision = "a2b3c4d50016"
down_revision = "f1a2b3c40015"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("workflow_approvals",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("owner_scope", sa.String(), nullable=False),
        sa.Column("workflow_id", sa.String(), nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("fingerprint", sa.String(), nullable=False),
        sa.Column("proposal", sa.JSON(), nullable=False),
        sa.Column("requested_by", sa.String(), nullable=False),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.Column("expires_at", sa.Float(), nullable=False),
        sa.Column("decided_by", sa.String()),
        sa.Column("decided_at", sa.Float()),
        sa.Column("run_id", sa.String()))
    op.create_index("ix_workflow_approvals_inbox", "workflow_approvals", ["owner_scope", "state", "created_at"])


def downgrade():
    op.drop_table("workflow_approvals")
