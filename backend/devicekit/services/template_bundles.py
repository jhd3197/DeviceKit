"""Move a reviewed private recipe and its screen fixtures between DeviceKit workspaces."""
from copy import deepcopy
import hashlib
import json
import re

from devicekit.db import session_scope
from devicekit.models.automation import LibraryItem
from devicekit.services import feed_connections, phone_library as library, portable_logic, screen_actions as screens
from devicekit.services.private_templates import portable
from devicekit.services.template_children import validate_requirement
from devicekit.services.template_catalog import ReviewChanged

FORMAT = "devicekit-template/1"
NESTED_FORMAT = "devicekit-template/2"
BRANCH_FORMAT = "devicekit-template/3"
CASE_FORMAT = "devicekit-template/4"
ACCOUNT_FORMAT = "devicekit-template/5"
CHECK_FORMAT = "devicekit-template/6"
ITEM_FORMAT = "devicekit-template/7"
CONTROL_FORMAT = "devicekit-template/8"
CONTEXT_FORMATS = (CHECK_FORMAT, ITEM_FORMAT, CONTROL_FORMAT)
CHECK_OPTIONS = {"landmarks", "rejected", "version_range"}
MAX_BYTES = 512 * 1024
SLUG = re.compile(r"[a-z][a-z0-9-]{0,63}")
CHECK_KEY = re.compile(r"check-[1-9][0-9]?")


def _bytes(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()


def package_checksum(bundle):
    return hashlib.sha256(_bytes(bundle)).hexdigest()


def _nodes(recipe):
    return (recipe.get("graph") or {}).get("nodes", recipe["steps"])


def _format(recipe):
    if recipe["graph"] and any(node["type"] in portable_logic.TYPES for node in _nodes(recipe)):
        return BRANCH_FORMAT
    return NESTED_FORMAT if "children" in recipe else FORMAT


def _recorded_controls(recipe):
    return [{"step":step.get("id"), "resource":step["config"].get("resource_id"),
             "version_code":step["config"]["selector_version"]}
            for step in _nodes(recipe) if step.get("type") in ("tap_by_resource_id", "dk.tap_by_resource_id")
            and "selector_version" in step.get("config", {})]


def _requirements(client, recipe):
    from devicekit.mixins.automation import STEP_TYPES
    specs = client.get_step_types()
    needs = {}
    for node in _nodes(recipe):
        kind = node["type"].removeprefix("dk.")
        if recipe["graph"] and node["type"] in {"manual-trigger", "call-flow", *portable_logic.TYPES}:
            continue
        spec = specs.get(kind)
        if spec is None:
            raise ValueError(f"The {kind} step is unavailable on this host.")
        driver = spec.get("driver")
        if driver is None and (kind not in STEP_TYPES or kind in getattr(client, "_ext_step_types", {})):
            raise ValueError(f"The {kind} step has no identifiable driver version.")
        needs[kind] = driver
    return needs


def _check_evidence(value, contextual=False, item_scope=False):
    required = {"package", "selectors", "fixtures"}
    if (not isinstance(value, dict) or not required <= value.keys()
            or value.keys() - required - (CHECK_OPTIONS if contextual else set()) - ({"within"} if item_scope else set())):
        raise ValueError("Each screen check needs a package, selectors and recorded layouts.")
    package, selectors, fixtures = value["package"], value["selectors"], value["fixtures"]
    if (not isinstance(package, str) or not screens.PACKAGE.fullmatch(package)
            or not isinstance(selectors, list) or not 1 <= len(selectors) <= 24
            or any(not isinstance(key, str) or not screens.RESOURCE.fullmatch(key)
                   or not key.startswith(package + ":id/") for key in selectors)
            or len(set(selectors)) != len(selectors)
            or not isinstance(fixtures, list) or not 1 <= len(fixtures) <= 24):
        raise ValueError("Invalid screen selectors or layouts.")
    landmarks = value.get("landmarks", [])
    rejected = value.get("rejected", [])
    if (not isinstance(landmarks, list) or len(landmarks) > 8
            or any(not isinstance(k, str) or not screens.RESOURCE.fullmatch(k) or not k.startswith(package + ":id/")
                   for k in landmarks) or len(set(landmarks)) != len(landmarks) or set(landmarks).intersection(selectors)
            or not isinstance(rejected, list) or len(rejected) > 24):
        raise ValueError("Invalid screen landmarks or rejected layouts.")
    if "version_range" in value:
        screens.version_range(value["version_range"])
    fields = set(selectors + landmarks)
    within = value.get("within")
    if "within" in value and (not isinstance(within, str) or not screens.RESOURCE.fullmatch(within)
                              or not within.startswith(package + ":id/") or within in fields):
        raise ValueError("Choose a distinct item container resource from the same Android app.")
    observed = set()
    for index, fixture in enumerate([*fixtures, *rejected]):
        passing = index < len(fixtures)
        if (not isinstance(fixture, dict) or set(fixture) - {"package", "resources", "version_code"} - ({"within","scope_count"} if within else set())
                or not {"package", "resources"} <= fixture.keys()
                or ("version_code" in fixture and (type(fixture["version_code"]) is not int or not 0 <= fixture["version_code"] < 2**63))
                or fixture["package"] != package or not isinstance(fixture["resources"], dict)
                or within and (fixture.get("within") != within or type(fixture.get("scope_count")) is not int
                               or not 0 <= fixture["scope_count"] <= 512 or fixture["scope_count"] != 1 and fixture["resources"])
                or fixture["resources"].keys() - fields
                or any(type(n) is not int or not 1 <= n <= 512 for n in fixture["resources"].values())
                or (screens.match(value, fixture) == "Verified") != passing):
            raise ValueError("A recorded layout does not match its expected screen check outcome.")
        if passing:
            observed.update(fixture["resources"])
    if observed != fields:
        raise ValueError("Every selector needs a passing recorded layout.")


def verify_providers(client, recipe, expected):
    if _bytes(expected) != _bytes(_requirements(client, recipe)):
        raise ValueError("The installed action provider, version or permissions differ from this template's requirements.")
    specs = client.get_step_types()
    builds = {}
    for kind, driver in expected.items():
        if driver is not None:
            build = specs[kind].get("driver_build")
            if not isinstance(build, str) or not re.fullmatch("[a-f0-9]{64}", build):
                raise ValueError(f"The installed archive for {kind} has no verified checksum.")
            builds[driver["slug"]] = build
    return builds


def _export(s, client, workspace, data):
    row = library._item(s, data.get("item"), workspace, "template")
    revision, entry = library._version(row, data)
    recipe = {key: deepcopy(entry[key]) for key in ("name", "inputs", "steps", "graph")}
    if entry.get("children"):
        recipe["children"] = deepcopy(entry["children"])
    if entry.get("account_role"):
        recipe["account_role"] = entry["account_role"]
    checks = {}
    refs = {}
    for cfg in screens.checks(recipe):
        local = cfg["action_id"]
        if local not in refs:
            ref = refs[local] = f"check-{len(refs)+1}"
            action = screens.action_row(s, local, workspace)
            check = action.history[action.selected-1]
            selected = set(check["selectors"] + check.get("landmarks", []))
            evidence = {k: check[k] for k in ("package", "selectors", "landmarks", "version_range", "within") if k in check}
            for field in ("fixtures", "rejected"):
                if field in check:
                    evidence[field] = [
                        {"package": layout["package"],
                         **({"within":check["within"],"scope_count":layout["scope_count"]} if "within" in check else {}),
                         **({"version_code": layout["version_code"]} if "version_code" in layout else {}),
                         "resources": {k: count for k, count in layout["resources"].items() if k in selected}}
                        for layout in check[field]]
            checks[ref] = evidence
        cfg["action_id"] = refs[local]
    cases = entry.get("regression_cases")
    file_format = ACCOUNT_FORMAT if recipe.get("account_role") else CASE_FORMAT if cases else _format(recipe)
    if any(CHECK_OPTIONS.intersection(check) for check in checks.values()):
        file_format = CHECK_FORMAT
    if any("within" in check for check in checks.values()):
        file_format = ITEM_FORMAT
    if _recorded_controls(recipe):
        file_format = CONTROL_FORMAT
    return {"format": file_format,
            **({"cases":deepcopy(cases)} if cases else {}),
            "slug": data.get("slug"), "release": data.get("release", revision),
            "recipe": recipe, "checks": checks, "requires": _requirements(client, recipe)}


def validate_shape(bundle):
    fields = {"format", "slug", "release", "recipe", "checks", "requires"}
    if isinstance(bundle, dict) and (bundle.get("format") == CASE_FORMAT or
                                    bundle.get("format") in (ACCOUNT_FORMAT, *CONTEXT_FORMATS) and "cases" in bundle):
        fields.add("cases")
    if (not isinstance(bundle, dict) or set(bundle) != fields
            or bundle["format"] not in (FORMAT, NESTED_FORMAT, BRANCH_FORMAT, CASE_FORMAT, ACCOUNT_FORMAT, *CONTEXT_FORMATS)
            or not isinstance(bundle["slug"], str) or not SLUG.fullmatch(bundle["slug"])
            or type(bundle["release"]) is not int or not 1 <= bundle["release"] <= 1_000_000
            or len(_bytes(bundle)) > MAX_BYTES):
        raise ValueError("Expected a supported template file with a lowercase package name and positive release number.")
    checks = bundle["checks"]
    if not isinstance(checks, dict) or len(checks) > 64 or any(not CHECK_KEY.fullmatch(k) for k in checks):
        raise ValueError("Invalid screen check references.")
    for check in checks.values():
        _check_evidence(check, contextual=bundle["format"] in CONTEXT_FORMATS,
                        item_scope=bundle["format"] in (ITEM_FORMAT, CONTROL_FORMAT))
    if bundle["format"] == ITEM_FORMAT and not any("within" in check for check in checks.values()):
        raise ValueError("A version 7 package needs an item-scoped screen check.")
    if bundle["format"] == CHECK_FORMAT and not any(CHECK_OPTIONS.intersection(check) for check in checks.values()):
        raise ValueError("A version 6 package needs a contextual screen check.")

    recipe = bundle["recipe"]
    keys = {"name", "inputs", "steps", "graph"}
    if bundle["format"] == ACCOUNT_FORMAT or (bundle["format"] in CONTEXT_FORMATS and isinstance(recipe, dict) and "account_role" in recipe):
        keys.add("account_role")
    if bundle["format"] == NESTED_FORMAT or (bundle["format"] in (BRANCH_FORMAT, CASE_FORMAT, ACCOUNT_FORMAT, *CONTEXT_FORMATS) and isinstance(recipe, dict) and "children" in recipe):
        keys.add("children")
    if not isinstance(recipe, dict) or set(recipe) != keys:
        raise ValueError("Invalid recipe fields.")
    children = recipe.get("children", {})
    if "children" in recipe:
        if (not isinstance(children, dict) or not 1 <= len(children) <= 64
                or any(not re.fullmatch(r"child-[1-9][0-9]?", k) for k in children)):
            raise ValueError("Invalid child package roles.")
        for requirement in children.values():
            validate_requirement(requirement)
    name = library._name(recipe)
    if not isinstance(recipe["inputs"], dict):
        raise ValueError("Expected typed template inputs.")
    from devicekit.services.template_catalog import validate_manual_graph
    validate_manual_graph(recipe["graph"])
    if not isinstance(recipe["steps"], list) or any(
            not isinstance(n, dict) or not isinstance(n.get("type"), str) or not isinstance(n.get("config"), dict)
            for n in _nodes(recipe)):
        raise ValueError("Expected a list of template steps with configuration objects.")
    if bundle["format"] not in (CASE_FORMAT, ACCOUNT_FORMAT, *CONTEXT_FORMATS) and bundle["format"] != _format(recipe):
        raise ValueError("The template file format does not match its graph features.")
    if bool(_recorded_controls(recipe)) != (bundle["format"] == CONTROL_FORMAT):
        raise ValueError("Version-pinned recorded controls require template format 8.")
    return name, recipe, checks


def _validate(client, bundle):
    name, recipe, checks = validate_shape(bundle)
    children = recipe.get("children", {})
    # Recompile the recipe with empty local bindings. This verifies every portable
    # field against the installed action schema, independent of declarations in the file.
    example = deepcopy(recipe)
    for node in _nodes(example):
        if example["graph"] and node["type"] in portable_logic.TYPES:
            continue
        for key, value in node["config"].items():
            if isinstance(value, dict) and set(value) == {"$input"}:
                # Keep the equivalence of source bindings when validating a graph
                # that reads the same local inbox at several nodes.
                feed_input = key == "source_id" and node["type"].removeprefix("dk.") in feed_connections.ACTIONS
                node["config"][key] = value["$input"] if feed_input else None
    used = set()
    def reference(key):
        if not isinstance(key, str) or key not in checks:
            raise ValueError("The recipe references a missing screen check.")
        used.add(key)
        return key
    def child_reference(key):
        if key not in children:
            raise ValueError("The recipe references a missing child package.")
        return children[key]
    builds = verify_providers(client, recipe, bundle["requires"])
    compiled = portable(None, client, example, name, check_reference=reference, child_reference=child_reference)
    if _bytes(compiled) != _bytes(recipe) or used != checks.keys():
        raise ValueError("The recipe contains unclassified values, unsupported fields or unused screen checks.")
    if "cases" in bundle:
        from devicekit.services.template_cases import verify
        verify(recipe, bundle["cases"], portable=True)
    return builds


def transfer(client, workspace, data, *, exporting, collection=None):
    with library._lock, session_scope() as s:
        bundle = _export(s, client, workspace, data) if exporting else data.get("bundle")
        builds = _validate(client, bundle)
        checksum = package_checksum(bundle)
        origin = {"slug": bundle["slug"], "release": bundle["release"], "sha256": checksum,
                  "requires": bundle["requires"]}
        if collection:
            origin["collection"] = collection
        if exporting:
            return {"bundle": bundle, "sha256": checksum}
        # The same package can have several private revisions. Earlier installations
        # retain their check IDs and bindings when the next release is imported.
        row, existing = None, None
        for item in s.query(LibraryItem).filter_by(workspace_id=workspace, kind="template"):
            for index, entry in enumerate(item.history, 1):
                previous = entry.get("origin") or {}
                if previous.get("slug") != origin["slug"]:
                    continue
                row = item
                if previous["release"] == origin["release"]:
                    if previous["sha256"] != checksum:
                        raise ReviewChanged("This release number already identifies different content.")
                    existing = index
        plan = {"origin": origin, "local_driver_builds": builds, "existing": existing, "item": row.id if row else None,
                "revision": existing or (len(row.history)+1 if row else 1),
                "layouts_verified": sum(len(check["fixtures"]) + len(check.get("rejected", []))
                                        for check in bundle["checks"].values()),
                "cases_verified": [case["name"] for case in bundle.get("cases", [])],
                "before": row.history[-1].get("origin") if row else None}
        if controls := _recorded_controls(bundle["recipe"]):
            plan["recorded_controls"] = controls
        if library._review(data, plan):
            return plan
        if existing:
            return {"id": row.id, "version": existing}
        recipe = deepcopy(bundle["recipe"])
        local = {}
        for key, check in bundle["checks"].items():
            entry = {**check, "name": f"{recipe['name']} · {key}"}
            local[key] = library._append(s, workspace, "check", entry).id
        for cfg in screens.checks(recipe):
            cfg["action_id"] = local[cfg["action_id"]]
        if bundle.get("cases"):
            recipe["regression_cases"] = deepcopy(bundle["cases"])
        row = library._append(s, workspace, "template", {**recipe, "origin": origin}, row)
        return {"id": row.id, "version": row.selected}
