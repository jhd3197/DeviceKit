"""Review one selector replacement on the failed step and edit only the saved draft."""
from copy import deepcopy
import time

from devicekit.db import lock_for_edit, session_scope
from devicekit.models import Automation, AutomationRun
from devicekit.services import screen_actions
from devicekit.services.phone_library import digest
from devicekit.services.run_outcomes import BlockRun
from devicekit.services.run_reviews import owner_scope
from devicekit.services.template_catalog import ReviewChanged, fingerprint


TYPES = {"tap_by_resource_id", "tap_by_text", "assert_element", "wait_for_element"}


def draft_signature(doc):
    return digest([fingerprint(doc), doc.get("phone_assignment"), doc.get("template_source"), doc.get("execution_limits")])


def original_resource(step):
    config = step.get("config") or {}
    return config.get("resource_id") if step["type"] == "tap_by_resource_id" else config.get("value") if config.get("by") == "resource_id" else None


def propose(client, step, device):
    from devicekit.mixins.automation import STEP_TYPES
    kind = step["type"]
    if kind not in TYPES or client.step_type_registry().get(kind) is not STEP_TYPES[kind]:
        return None
    original = original_resource(step)
    # Resolving a variable or guessing a different foreground app requires editing the workflow.
    if any("{{" in str(value) for value in (step.get("config") or {}).values()):
        return None
    screen = screen_actions.capture(client, device=device)
    if original and (not screen_actions.RESOURCE.fullmatch(original) or not original.startswith(screen["package"] + ":id/")):
        return None
    if screen.get("version_code") is None or original and screen["resources"].get(original):
        return None
    choices = sorted(key for key, count in screen["resources"].items() if count == 1)
    if not choices or len(choices) > 160:
        return None
    hint = original or (step.get("config") or {}).get("text") or (step.get("config") or {}).get("value")
    if not isinstance(hint, str):
        return None
    words = screen_actions._resource_words(hint.replace(" ", "_"))
    local = []
    for key in choices:
        candidate = screen_actions._resource_words(key)
        if words and candidate and (words <= candidate or candidate <= words):
            local.append(key)
    if len(local) == 1:
        resource, method = local[0], "resource_name"
    else:
        select = getattr(client, "choose_repair_resource", None)
        if not select or not original:
            return None
        resource, method = select(original, choices), "model"
    if not isinstance(resource, str) or resource not in choices:
        return None
    return {"resource":resource, "package":screen["package"], "version_code":screen["version_code"],
            "method":method, "step_signature":digest(step)}


def replacement(step, proposal):
    config = dict(step.get("config") or {})
    resource = proposal["resource"]
    kind = step["type"]
    if kind in ("tap_by_resource_id", "tap_by_text"):
        config.pop("text", None)
        config["resource_id"] = resource
        kind = "tap_by_resource_id"
    else:
        config.update(by="resource_id", value=resource)
    config["selector_version"] = proposal["version_code"]
    return {**step, "type":kind, "config":config}


def verify_selector(client, config, device):
    resource = config.get("resource_id") or config.get("value")
    if not isinstance(resource, str) or not screen_actions.RESOURCE.fullmatch(resource):
        raise BlockRun("selector_changed", "Review the repaired resource ID.")
    if "resource_id" in config:
        try:
            selected = screen_actions.tap_control(client.get_device(device), resource=resource)
        except ValueError as exc:
            raise BlockRun("selector_changed", str(exc)) from None
        version = config.get("selector_version")
        if type(version) is not int or selected["selector_version"] != version:
            raise BlockRun("selector_changed", "The app version changed. Review the selector again.")
        return {"resource":resource,"matches":1,"version_code":version}
    screen = screen_actions.capture(client, device=device)
    if not resource.startswith(screen["package"] + ":id/") or screen["resources"].get(resource) != 1:
        raise BlockRun("selector_changed", "The repaired resource must match exactly one visible element in the reviewed app.")
    if "selector_version" in config and screen.get("version_code") != config["selector_version"]:
        raise BlockRun("selector_changed", "The app version changed. Review the selector again.")
    return {"resource":resource,"matches":1,"version_code":screen.get("version_code")}


def review(client, workspace, run_id, actor, data):
    if not isinstance(data, dict) or data.keys() - {"fingerprint", "commit"}:
        raise ValueError("Review the selector from the saved run.")
    with session_scope() as s:
        run = lock_for_edit(s, s.query(AutomationRun).filter_by(id=run_id,owner_scope=owner_scope(workspace))).one_or_none()
        if not run or (run.trigger or {}).get("outcome", {}).get("code") != "selector_review":
            raise LookupError("Unknown selector proposal in this workspace.")
        previous = run.trigger.get("selector_decision")
        if previous:
            if data.get("commit") is True and data.get("fingerprint") != previous["fingerprint"]:
                raise ReviewChanged("A different review already updated this draft.")
            return previous
        row = s.query(Automation).filter_by(id=run.automation_id, workspace_id=workspace).with_for_update().one_or_none()
        if not row or row.workspace_id != workspace:
            raise LookupError("The original workflow is unavailable.")
        index = run.current_step_index
        if row.graph or draft_signature(row.to_dict()) != run.trigger.get("repair_draft") or not 0 <= index < len(row.steps):
            raise ReviewChanged("The workflow or its binding changed. Run the current draft to review a new repair.")
        step = row.steps[index]
        proposal = run.step_results[index]["selector_proposal"]
        if step["type"] not in TYPES or digest(step) != proposal["step_signature"]:
            raise ReviewChanged("The failed step changed. Review the current draft.")
        revised = replacement(step, proposal)
        from devicekit.mixins.automation import STEP_TYPES
        if client.step_type_registry().get(revised["type"]) is not STEP_TYPES[revised["type"]]:
            raise ReviewChanged("The installed action changed. Review its provider.")
        plan = {"workflow":row.id,"index":index,"before":step,"after":revised,"package":proposal["package"],
                "version_code":proposal["version_code"],"method":proposal["method"],"state":"proposed"}
        plan["fingerprint"] = digest([run_id, plan, run.trigger["repair_draft"]])
        if data.get("commit") is not True:
            return plan
        if plan["fingerprint"] != data.get("fingerprint"):
            raise ReviewChanged("Review the current selector before applying it.")
        steps = deepcopy(row.steps)
        steps[index] = revised
        row.steps, row.updated_at = steps, time.time()
        receipt = {"state":"applied","workflow":row.id,"index":index,"actor":actor,
                   "workflow_fingerprint":fingerprint(row.to_dict()),
                   "fingerprint":plan["fingerprint"],"applied_at":row.updated_at}
        run.trigger = {**run.trigger, "selector_decision":receipt}
        return receipt
