"""Keep workflow execution policies and cross-worker usage counters."""
from alembic import op
import sqlalchemy as sa

revision = "c4d5e6f70018"
down_revision = "b3c4d5e60017"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("automations", sa.Column("execution_limits", sa.JSON()))
    op.add_column("automation_runs", sa.Column("budget_id", sa.String()))
    op.create_table(
        "workflow_run_budgets",
        sa.Column("id", sa.String(), sa.ForeignKey("automation_runs.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("deadline_at", sa.Float(), nullable=False),
        sa.Column("limits", sa.JSON(), nullable=False),
        *(sa.Column(key, sa.Integer(), nullable=False) for key in ("attempts", "items", "repairs", "branches")),
    )


def downgrade():
    op.drop_table("workflow_run_budgets")
    with op.batch_alter_table("automation_runs") as batch:
        batch.drop_column("budget_id")
    with op.batch_alter_table("automations") as batch:
        batch.drop_column("execution_limits")
