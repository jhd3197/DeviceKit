"""Preserve the publishing workspace on jobs and schedules, including existing history."""
from alembic import op
import sqlalchemy as sa

revision = "e6f708190020"
down_revision = "d5e6f7080019"
branch_labels = None
depends_on = None


def upgrade():
    for table in ("scheduled_jobs", "jobs"):
        op.add_column(table, sa.Column("visibility_scope", sa.String()))
        op.create_index(f"ix_{table}_visibility_scope", table, ["visibility_scope"])
    # Older schedule deliveries used the schedule name alone. An unidentifiable
    # workflow owner stays private even if its workflow was removed.
    for table in ("scheduled_jobs", "jobs"):
        op.execute(f"""UPDATE {table} SET visibility_scope = CASE
            WHEN owner_type = 'automation' THEN COALESCE(
                (SELECT CASE WHEN a.workspace_id IS NULL THEN 'global' ELSE 'workspace:' || a.workspace_id END
                 FROM automations a WHERE a.id = {table}.owner_id), 'unresolved')
            WHEN owner_type = 'automation_run' THEN COALESCE(
                (SELECT r.owner_scope FROM automation_runs r WHERE r.id = {table}.owner_id), 'unresolved')
            WHEN owner_type = 'event_trigger' AND owner_id LIKE 'automation.run.%' THEN 'unresolved'
            ELSE 'host' END""")
    op.execute("""UPDATE jobs SET visibility_scope = COALESCE(
        (SELECT s.visibility_scope FROM scheduled_jobs s WHERE
            s.id = jobs.scheduled_job_id OR (jobs.scheduled_job_id IS NULL AND s.name = jobs.owner_id)),
        'unresolved') WHERE owner_type = 'schedule'""")
    op.execute("""UPDATE notifications SET recipient = COALESCE(
        (SELECT CASE WHEN r.owner_scope = 'global' THEN 'default' ELSE r.owner_scope END
         FROM automation_runs r WHERE r.id = notifications.subject_id), 'workspace:unresolved')
        WHERE subject_type = 'automation_run' AND recipient = 'default'""")
    op.execute("""UPDATE jobs SET visibility_scope =
        (SELECT CASE WHEN n.recipient = 'default' THEN 'global' ELSE n.recipient END
         FROM notifications n WHERE n.id = jobs.owner_id)
        WHERE owner_type = 'notification' AND EXISTS
        (SELECT 1 FROM notifications n WHERE n.id = jobs.owner_id AND n.subject_type = 'automation_run')""")


def downgrade():
    for table in ("jobs", "scheduled_jobs"):
        op.drop_index(f"ix_{table}_visibility_scope", table_name=table)
        with op.batch_alter_table(table) as batch:
            batch.drop_column("visibility_scope")
