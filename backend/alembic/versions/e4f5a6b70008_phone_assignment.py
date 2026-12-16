"""Store workflow phone assignments and active screen owners."""
from alembic import op
import sqlalchemy as sa

revision = "e4f5a6b70008"
down_revision = "d3e4f5a60007"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("automations", sa.Column("phone_assignment", sa.JSON()))
    op.create_table("screen_reservations", sa.Column("screen", sa.String(), primary_key=True),
                    sa.Column("device_id", sa.String(), nullable=False),
                    sa.Column("run_id", sa.String(), nullable=False),
                    sa.Column("acquired_at", sa.Float(), nullable=False))


def downgrade():
    op.drop_table("screen_reservations")
    op.drop_column("automations", "phone_assignment")
