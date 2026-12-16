"""Record per-attempt results for local action repair and rollout comparisons."""
from alembic import op
import sqlalchemy as sa

revision = "d9e0f1a20013"
down_revision = "c8d9e0f10012"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("action_observations",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("run_id", sa.String(), sa.ForeignKey("automation_runs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("owner_scope", sa.String(), nullable=False),
        sa.Column("device", sa.String(), nullable=False),
        sa.Column("identity", sa.String(), nullable=False),
        sa.Column("action", sa.String(), nullable=False),
        sa.Column("action_name", sa.String(), nullable=False),
        sa.Column("check_id", sa.String()),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("package", sa.String(), nullable=False),
        sa.Column("version_code", sa.BigInteger()),
        sa.Column("mode", sa.String(), nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("reason", sa.String()),
        sa.Column("observed_at", sa.Float(), nullable=False))
    op.create_index("ix_action_observations_run_id", "action_observations", ["run_id"])
    op.create_index("ix_action_observations_scope_time", "action_observations", ["owner_scope", "observed_at"])


def downgrade():
    op.drop_table("action_observations")
