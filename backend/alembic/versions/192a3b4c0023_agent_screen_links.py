"""Map enrolled agents to local Android screen profiles after a device challenge."""
from alembic import op
import sqlalchemy as sa

revision = "192a3b4c0023"
down_revision = "08192a3b0022"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("agent_screen_links",
        sa.Column("agent_id", sa.String(), sa.ForeignKey("agent_devices.device_id", ondelete="CASCADE"), primary_key=True),
        sa.Column("owner_scope", sa.String(), nullable=False), sa.Column("generation", sa.String(), unique=True, nullable=False),
        sa.Column("identity", sa.String(), nullable=False), sa.Column("device", sa.String(), nullable=False),
        sa.Column("android_user", sa.Integer(), nullable=False), sa.Column("user_serial", sa.Integer(), nullable=False),
        sa.Column("version_code", sa.Integer(), nullable=False), sa.Column("key_epoch", sa.String(), nullable=False),
        sa.Column("verified_at", sa.Float(), nullable=False),
        sa.UniqueConstraint("identity", "user_serial", name="uq_agent_screen_profile"))
    op.create_index("ix_agent_screen_links_owner_scope", "agent_screen_links", ["owner_scope"])


def downgrade():
    op.drop_table("agent_screen_links")
