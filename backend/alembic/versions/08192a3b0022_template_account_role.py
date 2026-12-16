"""Keep portable Reader account requirements on installed and cloned workflows."""
from alembic import op
import sqlalchemy as sa

revision = "08192a3b0022"
down_revision = "f708192a0021"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("automations", sa.Column("account_role", sa.String()))


def downgrade():
    with op.batch_alter_table("automations") as batch:
        batch.drop_column("account_role")
