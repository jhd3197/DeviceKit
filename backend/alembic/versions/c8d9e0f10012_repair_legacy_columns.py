"""Restore workspace and authentication columns missing from some stamped legacy installs."""
from alembic import op
import sqlalchemy as sa

revision = "c8d9e0f10012"
down_revision = "b7c8d9e00011"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    columns = {c["name"] for c in inspector.get_columns("users")}
    if "totp_enabled" not in columns and "totp_secret" in columns:
        if bind.execute(sa.text("SELECT 1 FROM users WHERE totp_secret IS NOT NULL LIMIT 1")).first():
            raise ValueError("Restore the missing TOTP enrollment status from a known backup before upgrading.")
    for col in (sa.Column("totp_secret", sa.String()), sa.Column("backup_codes", sa.JSON()),
                sa.Column("totp_enabled", sa.Boolean(), nullable=False, server_default=sa.false())):
        if col.name not in columns:
            op.add_column("users", col)
    for table in ("saved_queries", "agent_devices"):
        if "workspace_id" not in {c["name"] for c in inspector.get_columns(table)}:
            op.add_column(table, sa.Column("workspace_id", sa.String()))
        index = f"ix_{table}_workspace_id"
        if index not in {i["name"] for i in inspector.get_indexes(table)}:
            op.create_index(index, table, ["workspace_id"])


def downgrade():
    # The earlier workspace and TOTP revisions own these columns. Retain the data
    # they expect when crossing this repair in reverse.
    pass
