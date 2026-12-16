"""Keep cancellation visible to workers after admission and between actions."""
from alembic import op
import sqlalchemy as sa

revision = "b3c4d5e60017"
down_revision = "a2b3c4d50016"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("automation_runs", sa.Column("cancel_requested_at", sa.Float(), nullable=True))


def downgrade():
    with op.batch_alter_table("automation_runs") as batch:
        batch.drop_column("cancel_requested_at")
