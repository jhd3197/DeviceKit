"""Preserve run ownership and bring interrupted runs into the review inbox."""
from alembic import op
import sqlalchemy as sa

revision = "f5a6b7c80009"
down_revision = "e4f5a6b70008"
branch_labels = None
depends_on = None


def upgrade():
    for name, kind in (("owner_scope", sa.String()), ("review_state", sa.String()),
                       ("review_receipt", sa.JSON())):
        op.add_column("automation_runs", sa.Column(name, kind))
    runs = sa.table("automation_runs", sa.column("automation_id"), sa.column("owner_scope"),
                    sa.column("trigger", sa.JSON()), sa.column("status"), sa.column("review_state"))
    flows = sa.table("automations", sa.column("id"), sa.column("workspace_id", sa.String()))
    owner = sa.select(sa.case((flows.c.workspace_id.is_(None), "global"),
                              else_=sa.literal("workspace:") + flows.c.workspace_id)).where(
        flows.c.id == runs.c.automation_id).scalar_subquery()
    op.execute(runs.update().values(owner_scope=owner))
    # The separate HTTPS service uses host-local grants in place of workflow rows.
    op.execute(runs.update().where(runs.c.owner_scope.is_(None),
                                   runs.c.trigger["type"].as_string() == "remote_template")
               .values(owner_scope="global"))
    op.execute(runs.update().where(runs.c.status.in_(("failed", "cancelled")),
                                   runs.c.trigger["needs_review"].as_boolean().is_(True))
               .values(review_state="open"))
    op.create_index("ix_run_review_inbox", "automation_runs", ["owner_scope", "review_state", "finished_at"])


def downgrade():
    op.drop_index("ix_run_review_inbox", table_name="automation_runs")
    for name in ("review_receipt", "review_state", "owner_scope"):
        op.drop_column("automation_runs", name)
