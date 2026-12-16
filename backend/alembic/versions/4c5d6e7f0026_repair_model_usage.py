"""Retain per-call repair model reservations and usage on the initiating workflow budget."""
from alembic import op
import sqlalchemy as sa

revision = "4c5d6e7f0026"
down_revision = "3b4c5d6e0025"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("workflow_run_budgets", sa.Column("model_usage", sa.JSON(), nullable=True))


def downgrade():
    op.drop_column("workflow_run_budgets", "model_usage")
