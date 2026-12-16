"""Bind a local name to an app-reported account on one phone and Android user."""
from alembic import op
import sqlalchemy as sa

revision = "d5e6f7080019"
down_revision = "c4d5e6f70018"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("workflow_app_accounts",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("owner_scope", sa.String(), nullable=False),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("package", sa.String(), nullable=False),
        sa.Column("phone_identity", sa.String(), nullable=False),
        sa.Column("user_serial", sa.Integer(), nullable=False),
        sa.Column("salt", sa.String(), nullable=False),
        sa.Column("proof", sa.String(), nullable=False),
        sa.UniqueConstraint("owner_scope", "name", name="uq_workflow_account_name"))


def downgrade():
    op.drop_table("workflow_app_accounts")
