"""Automation domain models: definitions, runs, and schedules.

``to_dict()`` reproduces the exact in-memory shape the AutomationMixin used, so the
``{'automations': [...], 'count': N}`` / run / schedule response envelopes and the
frontend stay untouched.
"""
from sqlalchemy import BigInteger, Column, String, Float, Integer, Boolean, Text, JSON, Index, ForeignKey, UniqueConstraint

from devicekit.db import Base


class Automation(Base):
    __tablename__ = "automations"

    id = Column(String, primary_key=True)
    name = Column(String, nullable=False)
    description = Column(Text, default="")
    steps = Column(JSON, default=list)
    tags = Column(JSON, default=list)
    created_at = Column(Float, nullable=False)
    updated_at = Column(Float, nullable=False)
    # plan 20 part 4: born-in-workspace. NULL = global (unscoped, pre-plan-20 behavior).
    workspace_id = Column(String, nullable=True, index=True)
    # plan 22: a tramo WorkflowDoc ({version, nodes, edges, meta}). NULL = linear
    # automation (the `steps` list stays authoritative); set = graph automation.
    graph = Column(JSON, nullable=True)
    # plan 22 part 4: per-automation inbound webhook token — the id *is* the auth
    # (POST /hooks/<token>). NULL until a webhook trigger is enabled.
    webhook_token = Column(String, nullable=True, index=True, unique=True)
    active_revision = Column(JSON, nullable=True)
    template_source = Column(JSON, nullable=True)
    hook_owner = Column(String, nullable=True)
    phone_assignment = Column(JSON, nullable=True)
    execution_limits = Column(JSON, nullable=True)
    account_role = Column(String, nullable=True)

    def to_dict(self):
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description or "",
            "steps": self.steps or [],
            "tags": self.tags or [],
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "workspace_id": self.workspace_id,
            "graph": self.graph,
            # The token itself is credential-like (it *is* the webhook auth) — expose
            # presence here; the token string only via the webhook-token endpoints.
            "has_webhook": bool(self.webhook_token),
            "template_source": self.template_source,
            "phone_assignment": self.phone_assignment,
            "execution_limits": self.execution_limits,
            **({"account_role": self.account_role} if self.account_role else {}),
        }


class WorkflowSample(Base):
    __tablename__ = "workflow_samples"
    __table_args__ = (UniqueConstraint("automation_id", "name", name="uq_workflow_sample_name"),)

    id = Column(String, primary_key=True)
    automation_id = Column(String, ForeignKey("automations.id", ondelete="CASCADE"), nullable=False)
    name = Column(String(80), nullable=False)
    scenario = Column(JSON, nullable=False)
    expected = Column(JSON, nullable=False)


class ScreenReservation(Base):
    """A worker holds one physical screen until its run releases it."""
    __tablename__ = "screen_reservations"
    screen = Column(String, primary_key=True)
    device_id = Column(String, nullable=False)
    run_id = Column(String, nullable=False)
    acquired_at = Column(Float, nullable=False)


class SharedPost(Base):
    __tablename__ = "shared_posts"
    __table_args__ = (Index("ix_shared_post_inbox", "owner_scope", "dismissed", "created_at"),)

    owner_scope = Column(String, primary_key=True)
    post_id = Column(String(20), primary_key=True)
    topic = Column(String(80), nullable=False)
    created_at = Column(Float, nullable=False)
    dismissed = Column(Boolean, nullable=False, default=False)

    def to_dict(self):
        return {"post_id": self.post_id, "url": "https://x.com/i/web/status/" + self.post_id,
                "topic": self.topic, "created_at": self.created_at, "dismissed": self.dismissed}


class LibraryItem(Base):
    """Private, append-only revision history; selected revision can move back."""
    __tablename__ = "automation_library"

    id = Column(String, primary_key=True)
    workspace_id = Column(String, nullable=True, index=True)
    kind = Column(String, nullable=False)
    history = Column(JSON, nullable=False)
    selected = Column(Integer, nullable=False)


class AutomationRun(Base):
    __tablename__ = "automation_runs"
    __table_args__ = (Index("ix_run_review_inbox", "owner_scope", "review_state", "finished_at"),)

    id = Column(String, primary_key=True)
    automation_id = Column(String, index=True)
    automation_name = Column(String, default="")
    device_id = Column(String, index=True)
    status = Column(String, default="running")
    started_at = Column(Float, index=True)
    finished_at = Column(Float, nullable=True)
    total_steps = Column(Integer, default=0)
    completed_steps = Column(Integer, default=0)
    current_step_index = Column(Integer, default=0)
    step_results = Column(JSON, default=list)
    error = Column(Text, nullable=True)
    self_heal = Column(Boolean, default=False)
    # plan 22: 'linear' (step-list run) or 'graph' (WorkflowDoc run). For graph runs,
    # step_results holds per-node records and `trigger` the payload that started it
    # ({type: manual|webhook|cron|event, ...}).
    kind = Column(String, default="linear")
    trigger = Column(JSON, nullable=True)
    # NULL is reserved for legacy history whose deleted workflow cannot identify its owner.
    owner_scope = Column(String, nullable=True)
    review_state = Column(String, nullable=True)
    review_receipt = Column(JSON, nullable=True)
    cancel_requested_at = Column(Float, nullable=True)
    budget_id = Column(String, nullable=True)

    def to_dict(self):
        return {
            "id": self.id,
            "automation_id": self.automation_id,
            "automation_name": self.automation_name or "",
            "device_id": self.device_id,
            "status": self.status,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "total_steps": self.total_steps or 0,
            "completed_steps": self.completed_steps or 0,
            "current_step_index": self.current_step_index or 0,
            "step_results": self.step_results or [],
            "error": self.error,
            "self_heal": bool(self.self_heal),
            "kind": self.kind or "linear",
            "trigger": self.trigger,
            "owner_scope": self.owner_scope,
            "review_state": self.review_state,
            "review_receipt": self.review_receipt,
            "cancel_requested_at": self.cancel_requested_at,
            "budget_id": self.budget_id,
        }


class AppAccount(Base):
    __tablename__ = "workflow_app_accounts"
    __table_args__ = (UniqueConstraint("owner_scope", "name", name="uq_workflow_account_name"),)

    id = Column(String, primary_key=True)
    owner_scope = Column(String, nullable=False)
    name = Column(String(80), nullable=False)
    package = Column(String, nullable=False)
    phone_identity = Column(String, nullable=False)
    user_serial = Column(Integer, nullable=False)
    salt = Column(String, nullable=False)
    proof = Column(String, nullable=False)


class RunBudget(Base):
    """Counters shared by the initiating run and its independently queued device branches."""
    __tablename__ = "workflow_run_budgets"

    id = Column(String, ForeignKey("automation_runs.id", ondelete="CASCADE"), primary_key=True)
    limits = Column(JSON, nullable=False)
    deadline_at = Column(Float, nullable=False)
    attempts = Column(Integer, nullable=False, default=0)
    items = Column(Integer, nullable=False, default=0)
    repairs = Column(Integer, nullable=False, default=0)
    branches = Column(Integer, nullable=False, default=0)
    model_usage = Column(JSON, nullable=True)


class FeedConnection(Base):
    __tablename__ = "feed_connections"

    id = Column(String, primary_key=True)
    owner_scope = Column(String, nullable=False, index=True)
    name = Column(String, nullable=False)
    url = Column(String, nullable=False)
    kind = Column(String, nullable=False)
    secret_id = Column(String)
    max_age_hours = Column(Integer)
    min_interval_minutes = Column(Integer, nullable=False)
    enabled = Column(Boolean, nullable=False)
    revision = Column(Integer, nullable=False)
    last_attempt_at = Column(Float)
    last_success_at = Column(Float)
    lease = Column(String)
    lease_until = Column(Float)


class SourceIntake(Base):
    __tablename__ = "source_intakes"
    source_id = Column(String, ForeignKey("feed_connections.id", ondelete="CASCADE"), primary_key=True)
    key_hash = Column(String)
    key_expires_at = Column(Float)
    key_generation = Column(Integer, nullable=False, default=0)
    window_start = Column(Float)
    window_count = Column(Integer, nullable=False, default=0)


class SourcePendingItem(Base):
    __tablename__ = "source_pending_items"
    __table_args__ = (Index("ix_source_pending_time", "source_id", "received_at", "item_key"),)
    source_id = Column(String, ForeignKey("feed_connections.id", ondelete="CASCADE"), primary_key=True)
    item_key = Column(String, primary_key=True)
    title = Column(String, nullable=False)
    url = Column(String)
    published_at = Column(Float)
    received_at = Column(Float, nullable=False)


class FeedArticle(Base):
    __tablename__ = "feed_articles"
    __table_args__ = (Index("ix_feed_articles_source_seen", "source_id", "received_at"),)

    source_id = Column(String, ForeignKey("feed_connections.id", ondelete="CASCADE"), primary_key=True)
    item_key = Column(String, primary_key=True)
    title = Column(String, nullable=False)
    url = Column(String)
    published_at = Column(Float)
    received_at = Column(Float, nullable=False)


class FeedDigest(Base):
    __tablename__ = "feed_digests"
    __table_args__ = (Index("ix_feed_digests_source_time", "source_id", "created_at"),)

    source_id = Column(String, ForeignKey("feed_connections.id", ondelete="CASCADE"), primary_key=True)
    id = Column(String, primary_key=True)
    item_keys = Column(JSON, nullable=False)
    created_at = Column(Float, nullable=False)


class WorkflowApproval(Base):
    __tablename__ = "workflow_approvals"
    __table_args__ = (Index("ix_workflow_approvals_inbox", "owner_scope", "state", "created_at"),)

    id = Column(String, primary_key=True)
    owner_scope = Column(String, nullable=False)
    workflow_id = Column(String, nullable=False)
    state = Column(String, nullable=False)
    fingerprint = Column(String, nullable=False)
    proposal = Column(JSON, nullable=False)
    requested_by = Column(String, nullable=False)
    created_at = Column(Float, nullable=False)
    expires_at = Column(Float, nullable=False)
    decided_by = Column(String)
    decided_at = Column(Float)
    run_id = Column(String)


class TemplatePackage(Base):
    """One immutable release copied from a workspace's reviewed template source."""
    __tablename__ = "workflow_template_packages"

    owner_scope = Column(String, primary_key=True)
    source = Column(String, primary_key=True)
    slug = Column(String, primary_key=True)
    release = Column(Integer, primary_key=True)
    checksum = Column(String, nullable=False)
    summary = Column(JSON, nullable=False)
    bundle = Column(JSON, nullable=False)
    added_at = Column(Float, nullable=False)


class ActionObservation(Base):
    __tablename__ = "action_observations"
    __table_args__ = (Index("ix_action_observations_scope_time", "owner_scope", "observed_at"),)

    id = Column(Integer, primary_key=True)
    run_id = Column(String, ForeignKey("automation_runs.id", ondelete="CASCADE"), nullable=False, index=True)
    owner_scope = Column(String, nullable=False)
    device = Column(String, nullable=False)
    identity = Column(String, nullable=False)
    action = Column(String, nullable=False)
    action_name = Column(String, nullable=False)
    check_id = Column(String)
    revision = Column(Integer, nullable=False)
    package = Column(String, nullable=False)
    version_code = Column(BigInteger)
    mode = Column(String, nullable=False)
    state = Column(String, nullable=False)
    reason = Column(String)
    observed_at = Column(Float, nullable=False)


class AutomationSchedule(Base):
    __tablename__ = "automation_schedules"

    id = Column(String, primary_key=True)
    automation_id = Column(String, index=True)
    automation_name = Column(String, default="")
    device_id = Column(String)
    interval_minutes = Column(Float, default=0)
    enabled = Column(Boolean, default=True)
    last_run_at = Column(Float, nullable=True)
    next_run_at = Column(Float, nullable=True)
    created_at = Column(Float, nullable=False)

    def to_dict(self):
        return {
            "id": self.id,
            "automation_id": self.automation_id,
            "automation_name": self.automation_name or "",
            "device_id": self.device_id,
            "interval_minutes": self.interval_minutes,
            "enabled": bool(self.enabled),
            "last_run_at": self.last_run_at,
            "next_run_at": self.next_run_at,
            "created_at": self.created_at,
        }
