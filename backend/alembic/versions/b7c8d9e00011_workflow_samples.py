"""Save private, replayable workflow test cases with their expected traces."""
from alembic import op
import sqlalchemy as sa

revision = "b7c8d9e00011"
down_revision = "a6b7c8d90010"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "workflow_samples",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("automation_id", sa.String(), sa.ForeignKey("automations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("scenario", sa.JSON(), nullable=False),
        sa.Column("expected", sa.JSON(), nullable=False),
        sa.UniqueConstraint("automation_id", "name", name="uq_workflow_sample_name"),
    )


def downgrade():
    op.drop_table("workflow_samples")
