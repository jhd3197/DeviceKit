"""Bind a portable call-flow to an exact, locally installed child package."""
import hashlib
import json
import re

from devicekit.models import Automation
from devicekit.services.template_catalog import fingerprint, ReviewChanged


def validate_requirement(requirement):
    if (not isinstance(requirement, dict) or set(requirement) != {"slug", "release", "sha256"}
            or not isinstance(requirement["slug"], str) or not re.fullmatch("[a-z][a-z0-9-]{0,63}", requirement["slug"])
            or type(requirement["release"]) is not int or not 1 <= requirement["release"] <= 1_000_000
            or not isinstance(requirement["sha256"], str) or not re.fullmatch("[a-f0-9]{64}", requirement["sha256"])):
        raise ValueError("A child package needs an exact name, release and SHA-256.")


def pin(doc):
    source = (doc or {}).get("template_source") or {}
    origin = source.get("origin") or {}
    required = {key: origin.get(key) for key in ("slug", "release", "sha256")}
    if not origin or source.get("fingerprint") != fingerprint(doc):
        raise ValueError("Choose an unedited installed copy of a versioned child package.")
    validate_requirement(required)
    local = json.dumps([source, doc.get("phone_assignment")], sort_keys=True, separators=(",", ":")).encode()
    return {"workflow": doc["id"], "package": required, "binding_sha256": hashlib.sha256(local).hexdigest()}


def local_copy(session, workspace, key):
    row = session.get(Automation, key) if isinstance(key, str) else None
    if row is None or row.workspace_id != workspace:
        raise ValueError("Choose a child installed in this workspace.")
    return row.to_dict()


def resolve(session, client, workspace, requirements, choices, device, target_id):
    if not isinstance(choices, dict) or choices.keys() != requirements.keys():
        raise ValueError("Choose one installed workflow for each required child package.")
    bindings = {}
    phones = {device} if device else set()
    verified = set()
    for role, requirement in requirements.items():
        doc = local_copy(session, workspace, choices[role])
        bound = pin(doc)
        if bound["package"] != requirement:
            raise ValueError(f"Choose {requirement['slug']} release {requirement['release']} with the reviewed checksum.")
        bindings[role] = bound
        from devicekit.services.template_bundles import verify_providers
        from devicekit.services.workflow_dependencies import collect
        children = collect(doc, lambda key: local_copy(session, workspace, key))
        for child in (doc, *children.values()):
            if child["id"] == target_id:
                raise ValueError("This binding would make the parent call itself.")
            if child["id"] in verified:
                continue
            verified.add(child["id"])
            source = child.get("template_source") or {}
            origin = source.get("origin") or {}
            builds = verify_providers(client, child, origin["requires"])
            if builds != origin.get("installed_builds", {}):
                raise ReviewChanged("The installed child driver changed. Review its package first.")
            phones.update(filter(None, ((child.get("phone_assignment") or {}).get("device"), source.get("device"))))
    if len(phones) > 1:
        raise ValueError("The parent and child workflows must use the same phone.")
    return bindings, next(iter(phones), None)


def check(parent, child_id, doc):
    bindings = (parent.get("template_source") or {}).get("children")
    if not bindings:
        return
    try:
        current = pin(doc)
    except ValueError:
        current = None
    if not current or not any(bound["workflow"] == child_id and bound == current for bound in bindings.values()):
        raise ReviewChanged("A child package, local input or phone binding changed. Review the parent's installation.")
