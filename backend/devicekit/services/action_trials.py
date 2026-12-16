"""Review shared-action dependencies and select a revision for one physical phone."""
from collections import defaultdict, deque
import time
import uuid

from devicekit.models.automation import Automation, LibraryItem


def key(action):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "devicekit:action-trial:" + action))


def get(session, action):
    row = session.get(LibraryItem, key(action))
    return row.history[-1] if row else None


def candidate(client, device):
    if not isinstance(device, str) or not device.strip():
        raise ValueError("Select a connected phone for the trial.")
    probe = getattr(client, "screen_connection", None)
    connection = probe(device) if probe else None
    if not connection:
        raise ValueError("Connect the trial phone and check its identity.")
    return {"device": device, "identity": connection[0]}


def set_trial(session, action, phone, version=None):
    row = session.get(LibraryItem, key(action.id))
    if phone is None:
        if row:
            session.delete(row)
        return
    state = {**phone, "version": version, "started_at": time.time()}
    if row:
        row.history = [state]
    else:
        session.add(LibraryItem(id=key(action.id), workspace_id=action.workspace_id,
                                kind="action-trial", history=[state], selected=1))


def selected(config, device):
    from devicekit.services.workflow_screen import reserved_identity
    trial = config.get("trial")
    return trial if trial and reserved_identity(device) == trial["identity"] else config


def affected(session, workspace, matches):
    from devicekit.services.workflow_dependencies import references
    rows = (session.query(Automation.id, Automation.name, Automation.graph, Automation.steps, Automation.active_revision)
            .filter_by(workspace_id=workspace).order_by(Automation.id).all())
    drafts, parents = {}, defaultdict(set)
    for row in rows:
        doc = {"graph":row.graph, "steps":row.steps}
        if matches(doc):
            drafts[row.id] = "direct"
        for key in references(doc):
            parents[key].add(row.id)
    pending = deque(drafts)
    while pending:
        for parent in parents[pending.popleft()]:
            if parent not in drafts:
                drafts[parent] = "child"
                pending.append(parent)
    result = []
    for row in rows:
        active = None
        if row.active_revision:
            published = row.active_revision
            if matches(published):
                active = "direct"
            elif "_child_revisions" in published:
                if any(matches(child) for child in published["_child_revisions"].values()):
                    active = "child"
            elif any(key in drafts for key in references(published)):
                active = "child"
        if row.id in drafts or active:
            result.append({"id":row.id, "name":row.name, "draft":drafts.get(row.id), "active":active})
    return result
