"""Workspace-local library. Review tokens cover the exact change and its base revision."""
import hashlib
import json
from threading import RLock
import time
import uuid

from devicekit.db import session_scope
from devicekit.models.automation import Automation, LibraryItem
from devicekit.services import screen_actions as screens
from devicekit.services import reader_action
from devicekit.services import action_trials, template_children
from devicekit.services.private_templates import materialize, portable
from devicekit.services.template_catalog import fingerprint, ReviewChanged

_lock = RLock()


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def _review(data, plan):
    plan["fingerprint"] = digest(plan)
    if data.get("commit") is not True:
        return True
    if plan["fingerprint"] != data.get("fingerprint"):
        raise ReviewChanged("The preview changed. Review again before applying.")
    return False


def _item(s, id_, workspace, kind):
    row = s.get(LibraryItem, id_) if isinstance(id_, str) else None
    if not row or row.kind != kind or row.workspace_id != workspace:
        raise LookupError("Item missing in this workspace.")
    return row


def _copy(s, id_, workspace):
    row = s.get(Automation, id_) if isinstance(id_, str) else None
    if not row or row.workspace_id != workspace:
        raise LookupError("Workflow missing in this workspace.")
    return row


def _name(data):
    name = data.get("name")
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80:
        raise ValueError("Use a short display name without private information.")
    return name.strip()


def _append(s, workspace, kind, entry, row=None):
    if not row:
        row = LibraryItem(id=str(uuid.uuid4()), kind=kind, workspace_id=workspace, history=[])
        s.add(row)
    row.history = [*row.history, entry]
    row.selected = len(row.history)
    return row


def _version(row, data):
    v = data.get("version", row.selected)
    if type(v) is not int or not 1 <= v <= len(row.history):
        raise ValueError("Choose a saved version.")
    return v, row.history[v-1]


def _copies(s, workspace):
    return s.query(Automation).filter_by(workspace_id=workspace).order_by(Automation.id)


def _users(s, workspace, id_):
    return action_trials.affected(s, workspace, lambda doc: any(cfg.get("action_id") == id_ for cfg in screens.checks(doc)))


def _reader_users(s, workspace):
    return action_trials.affected(s, workspace, lambda doc: reader_action.steps(doc, reader_action.SAVE_TYPES))


def listing(workspace):
    with session_scope() as s:
        rows = s.query(LibraryItem).filter_by(workspace_id=workspace).all()
        trials = {row.id: row.history[-1] for row in rows if row.kind == "action-trial"}
        items = [{"kind": x.kind, "id": x.id, "selected": x.selected, "history": x.history,
                  "trial": trials.get(action_trials.key(x.id))}
                 for x in rows if x.kind != "action-trial"]
        copies = [{"id": x.id, "name": x.name, "source": x.template_source, "assignment": x.phone_assignment,
                   "edited": bool(x.template_source and x.template_source["fingerprint"] != fingerprint(x.to_dict()))}
                  for x in _copies(s, workspace)]
        from devicekit.services.feed_connections import choices
        from devicekit.services.run_reviews import owner_scope
        from devicekit.services import agent_screens, app_accounts
        accounts = app_accounts.choices(s, owner_scope(workspace))
        linked = agent_screens.choices(s, owner_scope(workspace))
        feeds = [{"id": source["id"], "name": source["name"],"kind":source["kind"]} for source in choices(s, owner_scope(workspace))
                 if source["enabled"]]
    return {"items": items, "copies": copies, "feeds": feeds, "agent_screens": linked, "reader_accounts": accounts}


def _install(s, workspace, doc, source, target=None):
    now = time.time()
    if target is None:
        target = Automation(id=str(uuid.uuid4()), workspace_id=workspace, created_at=now)
        s.add(target)
    target.updated_at = now
    for key, val in doc.items():
        setattr(target, key, val)
    target.template_source = source
    target.account_role = doc.get("account_role")
    return {"automation_id": target.id}


def template(client, workspace, data, install):
    with _lock, session_scope() as s:
        item_id = data.get("item")
        row = _item(s, item_id, workspace, "template") if item_id or install else None
        copy_id = data.get("copy")
        target = _copy(s, copy_id, workspace) if copy_id or not install else None
        if not install:
            entry = portable(s, client, target.to_dict(), _name(data))
            if "case_ids" in data:
                from devicekit.services import template_cases
                cases = template_cases.select(s, target, entry, data["case_ids"])
                if cases:
                    entry["regression_cases"] = cases
            plan = {"item": item_id, "copy": copy_id, "version": len(row.history)+1 if row else 1,
                    "before": row.history[-1] if row else None, "after": entry}
            if _review(data, plan):
                return plan
            return {"id": _append(s, workspace, "template", entry, row).id}
        v, entry = _version(row, data)
        device = data.get("device") or None
        if device is not None and (not isinstance(device, str) or not device.strip() or len(device) > 200):
            raise ValueError("Invalid phone binding.")
        children, device = template_children.resolve(s, client, workspace, entry.get("children", {}),
                                                     data.get("child_bindings", {}), device, copy_id)
        doc = materialize(s, client, entry, workspace, data.get("inputs", {}), child_bindings=children)
        source = {"id": row.id, "version": v, "device": device, "fingerprint": fingerprint(doc)}
        if children:
            source["children"] = children
        if entry.get("origin"):
            from devicekit.services.template_bundles import verify_providers
            builds = verify_providers(client, entry, entry["origin"]["requires"])
            source["origin"] = {**entry["origin"], "installed_builds": builds}
        if target:
            prev = target.template_source or {}
            if prev.get("id") != item_id or prev.get("device") != device:
                raise ValueError("Keep this copy's template and phone binding. Install a new copy to switch phones.")
            if prev["fingerprint"] != fingerprint(target.to_dict()):
                raise ReviewChanged("This copy has local edits. Install separately to preserve them.")
        plan = {"source": source, "copy": copy_id,
                "before": target.to_dict() if target else None, "after": doc}
        cases = entry.get("regression_cases", [])
        if cases:
            from devicekit.services import template_cases
            reports = template_cases.verify(doc, cases)
            plan["verified_cases"] = [c["name"] for c in cases]
        if _review(data, plan):
            return plan
        if not target:
            for existing in _copies(s, workspace):
                if (existing.template_source == source and not existing.active_revision
                        and fingerprint(existing.to_dict()) == source["fingerprint"]):
                    if cases:
                        template_cases.install(s, existing.id, v, cases, reports)
                    return {"automation_id": existing.id}
        result = _install(s, workspace, doc, source, target)
        if cases:
            s.flush()
            template_cases.install(s, result["automation_id"], v, cases, reports)
        return result


def describe_capture(workspace, item, screen):
    result = {"screen": screen, "fingerprint": digest(screen), "result": None}
    if item:
        with session_scope() as s:
            row = _item(s, item, workspace, "check")
            current = row.history[row.selected - 1]
            result.update(result=screens.match(current, screen), suggestions=screens.repair_suggestions(current, screen))
    return result


def item_container(workspace, data):
    requested = data.get("within") or None
    if not data.get("item"):
        return requested
    with session_scope() as s:
        row = _item(s, data["item"], workspace, "check")
        saved = row.history[row.selected - 1].get("within")
    if requested and saved != requested:
        raise ValueError("Use the saved item container for this check.")
    return saved


def screen(client, workspace, data, op):
    # Captures are rebuilt on confirmation. Never trust UI-provided fixtures.
    if op == "record" and data.get("expect", "verified") not in ("verified", "rejected"):
        raise ValueError("Choose whether this layout should verify or be rejected.")
    screen = (None if op == "select" else
              screens.capture(client, sample=data.get("sample"), device=data.get("device"), within=item_container(workspace, data)))
    if op == "capture":
        return describe_capture(workspace, data.get("item"), screen)
    if op == "record" and data.get("observation") and data["observation"] != digest(screen):
        raise ReviewChanged("The captured screen changed. Inspect it again before recording.")
    with _lock, session_scope() as s:
        item = data.get("item")
        row = _item(s, item, workspace, "check") if item or op == "select" else None
        current = row.history[row.selected-1] if row else None
        if op == "select":
            version, updated = _version(row, data)
        else:
            updated = screens.candidate(current, screen, data.get("resource"),
                                        current["name"] if current else _name(data),
                                        landmark=data.get("landmark"), versions=data.get("version_range"),
                                        reject=data.get("expect") == "rejected")
            version = len(row.history)+1 if row else 1
        fixtures = (current or {}).get("fixtures", []) + updated["fixtures"]
        fixtures = list({digest(f): f for f in fixtures}.values())
        trial_phone = action_trials.candidate(client, data["trial_device"]) if data.get("trial_device") else None
        if trial_phone and not row:
            raise ValueError("Create the shared check before staging a repair.")
        plan = {"device": data.get("device"), "sample": data.get("sample"),
                "trial": trial_phone, "prior_trial": action_trials.get(s, row.id) if row else None,
                "item": item, "before": current, "after": updated, "version": version,
                "previous": row.selected if row else None,
                "affected": _users(s, workspace, item) if row else [],
                "results": [screens.match(updated, f) for f in fixtures]}
        if updated.get("rejected"):
            plan["rejected_results"] = [screens.match(updated, f) for f in updated["rejected"]]
        if _review(data, plan):
            return plan
        default = row.selected if row else None
        if op == "select":
            row.selected = version
        else:
            row = _append(s, workspace, "check", updated, row)
        if trial_phone:
            row.selected = default
        action_trials.set_trial(s, row, trial_phone, version)
        if not current:
            doc = {"name": updated["name"], "description": "", "tags": [], "graph": None,
                   "steps": [{"id": "s1", "type": "screen_check", "config": {"action_id": row.id}}]}
            entry = _append(s, workspace, "template", {"inputs": {}, "name": doc["name"],
                            "graph": None, "steps": doc["steps"]})
            copy = _install(s, workspace, doc, {"id": entry.id, "version": 1,
                            "device": data.get("device") or None, "fingerprint": fingerprint(doc)})
            return {"id": row.id, "template": entry.id, **copy}
        return {"id": row.id}


def repair_reader(client, workspace, data):
    device = data.get("device")
    with _lock, session_scope() as s:
        row, version, previous = reader_action.policy(s, workspace)
        item, resource = reader_action.repair_candidate(client, device, previous)
        buttons = [*previous, resource]
        affected = _reader_users(s, workspace)
        trial_phone = action_trials.candidate(client, device) if data.get("trial_device") == device and device else None
        if data.get("trial_device") and not trial_phone:
            raise ValueError("Use the phone showing the candidate Reader button for its trial.")
        next_version = (len(row.history) if row else 1) + 1
        plan = {"device": device, "item": item, "previous": version, "version": next_version,
                "trial": trial_phone, "prior_trial": action_trials.get(s, row.id) if row else None,
                "before": previous, "after": buttons, "affected": affected}
        if _review(data, plan):
            return plan
        if row is None:
            row = LibraryItem(id=reader_action.policy_key(workspace), workspace_id=workspace,
                              kind="reader-save", selected=1, history=[{"buttons": previous}])
            s.add(row)
        row.history = [*row.history, {"buttons": buttons}]
        if not trial_phone:
            row.selected = next_version
        action_trials.set_trial(s, row, trial_phone, next_version)
        return {"version": next_version, "affected": affected}


def select_action(workspace, data):
    """Select a saved revision as the default and close the one-phone trial."""
    with _lock, session_scope() as s:
        row = s.get(LibraryItem, data.get("item"))
        if not row or row.workspace_id != workspace or row.kind not in ("check", "reader-save"):
            raise LookupError("Unknown shared action.")
        version, entry = _version(row, data)
        trial = action_trials.get(s, row.id)
        plan = {"item": row.id, "version": version, "previous": row.selected, "prior_trial": trial,
                "before": row.history[row.selected-1], "after": entry}
        plan["affected"] = _reader_users(s, workspace) if row.kind == "reader-save" else _users(s, workspace, row.id)
        if trial and trial["version"] == version:
            from devicekit.services.action_health import trial_evidence
            plan["trial_evidence"] = trial_evidence(s, workspace, row, trial)
        if _review(data, plan):
            return plan
        row.selected = version
        action_trials.set_trial(s, row, None)
        return {"item": row.id, "version": version}


def replay(workspace, data):
    """Only evaluate pure linear checks. No automation executor or device is reachable."""
    with session_scope() as s:
        doc = _copy(s, data.get("copy"), workspace).to_dict()
        if doc["graph"] or not doc["steps"] or any(x["type"] != "screen_check" for x in doc["steps"]):
            raise ValueError("Offline replay supports only a list of shared screen checks.")
        results = []
        for cfg in screens.checks(doc):
            row = screens.action_row(s, cfg.get("action_id"), workspace)
            action = row.history[row.selected-1]
            outcomes = ([{"result": screens.match(action, screens.capture(None, sample=data["sample"], within=action.get("within")))}]
                        if data.get("sample") else screens.replay_fixtures(action))
            results.extend({"check": action["name"], "version": row.selected, "layout": i, **outcome}
                           for i, outcome in enumerate(outcomes, 1))
        return {"results": results}
