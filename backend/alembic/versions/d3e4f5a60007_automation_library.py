"""Preserve deployed workflows when introducing drafts and the private library."""
from alembic import op
import sqlalchemy as sa

revision = "d3e4f5a60007"
down_revision = "c2d3e4f50006"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("automations", sa.Column("active_revision", sa.JSON()))
    op.add_column("automations", sa.Column("template_source", sa.JSON()))
    op.add_column("automations", sa.Column("hook_owner", sa.String()))
    op.create_table("automation_library",
                    sa.Column("id", sa.String(), primary_key=True),
                    sa.Column("workspace_id", sa.String(), index=True),
                    sa.Column("kind", sa.String(), nullable=False),
                    sa.Column("history", sa.JSON(), nullable=False),
                    sa.Column("selected", sa.Integer(), nullable=False))
    conn = op.get_bind()
    table = sa.Table("automations", sa.MetaData(), autoload_with=conn)
    schedules = sa.Table("automation_schedules", sa.MetaData(), autoload_with=conn)
    ids = set(conn.execute(sa.select(schedules.c.automation_id)).scalars())
    for row in conn.execute(sa.select(table)).mappings().all():
        types = {n.get("type") for n in (row["graph"] or {}).get("nodes", [])}
        if not (types & {"cron-trigger", "dk.event-trigger", "webhook-trigger"}
                or row["webhook_token"] or row["id"] in ids):
            continue
        snap = {k: row[k] for k in ("id", "name", "steps", "graph", "description", "tags", "workspace_id")}
        owner = ("graph" if "webhook-trigger" in types else "manual") if row["webhook_token"] else None
        conn.execute(table.update().where(table.c.id == row["id"]).values(
            active_revision=snap, hook_owner=owner))


def downgrade():
    op.drop_table("automation_library")
    for col in ("hook_owner", "template_source", "active_revision"):
        op.drop_column("automations", col)
