"""Read bounded summaries for an operator's workflow list without loading step results."""
from datetime import timezone
import time

from sqlalchemy import case, func, select

from devicekit.db import session_scope
from devicekit.jobs.models import ScheduledJob
from devicekit.models import Automation, AutomationRun, AutomationSchedule
from devicekit.models.automation import ActionObservation, WorkflowApproval
from devicekit.services.run_reviews import owner_scope


def summaries(workspace):
    scope = owner_scope(workspace)
    with session_scope() as s:
        ids = select(Automation.id).where(Automation.workspace_id == workspace)
        result = {key: {"last_live":None,"last_rehearsal":None,"last_verified":None,"next_start":None,
                        "review":None,"approval":None} for key in s.scalars(ids)}
        if not result:
            return result
        # Limit each lookup to one row per workflow/mode, including receipts outside the recent-runs panel.
        run = AutomationRun
        rehearsal = case((run.trigger["type"].as_string() == "rehearsal", 1), else_=0)
        rank = func.row_number().over(partition_by=(run.automation_id, rehearsal), order_by=(run.started_at.desc(),run.id.desc()))
        latest = (select(run.automation_id,run.id,run.status,run.started_at,rehearsal.label("rehearsal"),
                         run.trigger["outcome"]["code"].as_string().label("outcome"),rank.label("rank"))
                  .where(run.owner_scope == scope, run.automation_id.in_(ids)).subquery())
        for row in s.execute(select(latest).where(latest.c.rank == 1)):
            result[row.automation_id]["last_rehearsal" if row.rehearsal else "last_live"] = {
                "id":row.id,"status":row.status,"started_at":row.started_at,"outcome":row.outcome}
        obs = ActionObservation
        checks = (select(run.automation_id,obs.run_id,obs.action_name,obs.action,obs.observed_at,
                         func.row_number().over(partition_by=run.automation_id,order_by=(obs.observed_at.desc(),obs.id.desc())).label("rank"))
                  .join(run,run.id == obs.run_id).where(run.automation_id.in_(ids),run.owner_scope == scope,
                      obs.owner_scope == scope,obs.mode == "live",obs.state == "verified").subquery())
        for row in s.execute(select(checks).where(checks.c.rank == 1)):
            result[row.automation_id]["last_verified"] = {"run_id":row.run_id,"action":row.action_name or row.action,"at":row.observed_at}
        reviews = (select(run.automation_id,run.id,
                          func.count().over(partition_by=run.automation_id).label("count_open"),
                          func.row_number().over(partition_by=run.automation_id,order_by=(run.started_at,run.id)).label("rank"))
                   .where(run.owner_scope == scope,run.review_state == "open",run.automation_id.in_(ids)).subquery())
        for row in s.execute(select(reviews).where(reviews.c.rank == 1)):
            result[row.automation_id]["review"] = {"count":row.count_open,"id":row.id}
        pending = WorkflowApproval
        approvals = (select(pending.workflow_id,pending.id,
                            func.count().over(partition_by=pending.workflow_id).label("count_open"),
                            func.row_number().over(partition_by=pending.workflow_id,order_by=(pending.expires_at,pending.id)).label("rank"))
                     .where(pending.owner_scope == scope,pending.workflow_id.in_(ids),pending.state == "pending",
                            pending.expires_at > time.time()).subquery())
        for row in s.execute(select(approvals).where(approvals.c.rank == 1)):
            result[row.workflow_id]["approval"] = {"count":row.count_open,"id":row.id}
        interval = AutomationSchedule
        for workflow, at in s.execute(select(interval.automation_id,func.min(interval.next_run_at))
                .where(interval.automation_id.in_(ids),interval.enabled.is_(True),interval.next_run_at.is_not(None))
                .group_by(interval.automation_id)):
            result[workflow]["next_start"] = {"kind":"interval","at":at}
        cron = ScheduledJob
        for workflow, at in s.execute(select(cron.owner_id,cron.next_run_at).where(cron.owner_type == "automation",
                cron.owner_id.in_(ids),cron.kind == "automation.trigger.cron",cron.enabled.is_(True),cron.next_run_at.is_not(None))):
            timestamp = at.replace(tzinfo=timezone.utc).timestamp()
            previous = result[workflow]["next_start"]
            if not previous or timestamp < previous["at"]:
                result[workflow]["next_start"] = {"kind":"calendar","at":timestamp}
        return result
