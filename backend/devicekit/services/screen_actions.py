"""Versioned, read-only Android screen checks. A fixture contains resource counts only."""
from collections import Counter
from contextlib import nullcontext
from copy import deepcopy
import base64
import io
import re
import xml.etree.ElementTree as ET

from devicekit.db import session_scope
from devicekit.models.automation import LibraryItem
from devicekit.services import action_trials

PACKAGE = re.compile(r"[a-zA-Z][\w.]{1,127}", re.ASCII)
RESOURCE = re.compile(r"[a-zA-Z][\w.]{1,127}:id/[A-Za-z_]\w{0,95}", re.ASCII)
READER = "org.devicekit.reader"
SAMPLES = {
    "original": ["saved", "toolbar"],
    "updated": ["saved_marker", "toolbar"],
    "ambiguous": ["saved", "saved", "toolbar"],
    "login": ["sign_in"],
    "unsaved": ["save_item"],
    "other-item": ["saved", "other_item_header"],
}
SHELVES = {
    "shelf": [("field_notes_row", ["row_title", "row_saved"]), ("reading_list_row", ["row_title"])],
    "reordered-shelf": [("reading_list_row", ["row_title"]), ("field_notes_row", ["row_title", "row_saved"])],
    "other-book-saved": [("field_notes_row", ["row_title"]), ("reading_list_row", ["row_title", "row_saved"])],
    "ambiguous-shelf": [("field_notes_row", ["row_title", "row_saved"]), ("field_notes_row", ["row_title"])],
}


def _inventory(phone, within=None, *, controls_only=False):
    try:
        package = phone.app_current()["package"]
        xml = phone.dump_hierarchy()
        if (not PACKAGE.fullmatch(package) or phone.app_current()["package"] != package
                or len(xml) > 2_000_000 or "<!" in xml):
            raise ValueError()
        root = ET.fromstring(xml)
    except Exception:
        raise ValueError("Could not read a stable screen. Unlock the phone and reopen the app.") from None
    return _layout(package, root, within, controls_only=controls_only)


def _layout(package, root, within, *, controls_only=False):
    if within is not None and (not isinstance(within, str) or not RESOURCE.fullmatch(within)):
        raise ValueError("Choose an Android resource ID for the item container.")
    visible = []
    pending = [root]
    while pending:
        node = pending.pop()
        if node.get("visible-to-user") != "false":
            if node.tag == "node":
                visible.append(node)
            pending.extend(reversed(node))
    anchors = [node for node in visible if node.get("package") == package and node.get("resource-id") == within] if within else []
    descendants = None
    if within:
        descendants = set(anchors[0].iter("node")) - {anchors[0]} if len(anchors) == 1 else set()
    counts = Counter()
    elements = []
    foreign = []
    for node in visible:
        if node.get("password") == "true":
            raise ValueError("Password screen. Open the expected screen before recording.")
        resource = node.get("resource-id", "")
        match = re.fullmatch(r"\[(\d{1,5}),(\d{1,5})\]\[(\d{1,5}),(\d{1,5})\]", node.get("bounds", ""))
        bounds = tuple(map(int, match.groups())) if match else None
        if node.get("package") != package and bounds:
            foreign.append(bounds)
        if descendants is not None and node not in descendants:
            continue
        if node.get("package") == package and RESOURCE.fullmatch(resource) and resource.startswith(package + ":id/"):
            counts[resource] += 1
            if bounds and (not controls_only or node.get("clickable") == "true" and node.get("enabled") == "true"):
                elements.append((resource, bounds))
            elif controls_only and bounds and node.get("clickable") == "true":
                foreign.append(bounds)
        elif controls_only and bounds and node.get("clickable") == "true":
            foreign.append(bounds)
    if (not counts and within is None) or len(counts) > 512 or max(counts.values(), default=0) > 512 or len(anchors) > 512:
        raise ValueError("No usable set of Android resource IDs on this screen.")
    scope = {"within": within, "scope_count": len(anchors)} if within else {}
    return {"package": package, "resources": dict(counts), **scope}, elements, foreign


def app_version_code(phone, package):
    try:
        code = phone.app_info(package).get("versionCode")
        if isinstance(code, str) and re.fullmatch(r"[0-9]{1,18}", code):
            code = int(code)
        if type(code) is int and 0 <= code < 2**63:
            return code
    except Exception:  # Version reporting is optional on older automation transports.
        pass
    return None


def tap_control(phone, x=None, y=None, *, resource=None):
    """Resolve an operator's point to one enabled, clickable and uniquely named Android control."""
    screen, elements, overlays = _inventory(phone, controls_only=True)
    if resource is not None:
        targets = [bounds for key, bounds in elements if key == resource]
        if len(targets) != 1:
            raise ValueError("The recorded Android control is missing, disabled or ambiguous.")
        left, top, right, bottom = targets[0]
        x, y = (left + right) // 2, (top + bottom) // 2
    def contains(rect):
        left, top, right, bottom = rect
        return left <= x < right and top <= y < bottom
    matches = [resource for resource, rect in elements if contains(rect)]
    if (any(contains(rect) for rect in overlays) or len(matches) != 1 or screen["resources"][matches[0]] != 1
            or resource is not None and matches[0] != resource):
        raise ValueError("Choose one enabled control with a unique Android resource ID, or explicitly record coordinates.")
    version = app_version_code(phone, screen["package"])
    if version is None:
        raise ValueError("DeviceKit could not identify this app version for recording.")
    return {"resource_id":matches[0], "selector_version":version}


def capture(client, *, sample=None, device=None, within=None):
    if sample:
        if device or not isinstance(sample, str) or sample not in SAMPLES and sample not in SHELVES:
            raise ValueError("Choose a sample layout or a phone.")
        root = ET.Element("hierarchy")
        def add(parent, key):
            return ET.SubElement(parent, "node", {"package": READER, "resource-id": READER + ":id/" + key})
        for key in SAMPLES.get(sample, []):
            add(root, key)
        for container, keys in SHELVES.get(sample, []):
            row = add(root, container)
            for key in keys:
                add(row, key)
        return _layout(READER, root, within)[0]
    if not isinstance(device, str) or not device.strip():
        raise ValueError("Choose an Android phone.")
    from devicekit.services.workflow_screen import external_screen
    with external_screen(client, device) as verify:
        phone = client.get_device(device)
        screen, _, _ = _inventory(phone, within)
        code = app_version_code(phone, screen["package"])
        if code is not None:
            screen["version_code"] = code
        verify()
        return screen


def inspect_layout(client, device, expected_package=None, within=None):
    """Return one operator-requested frame. Only IDs and counts enter stored fixtures."""
    from PIL import ImageDraw
    from devicekit.services.workflow_screen import external_screen
    if not isinstance(device, str) or not device.strip():
        raise ValueError("Choose a connected Android phone.")
    with external_screen(client, device) as verify:
        phone = client.get_device(device)
        before = _inventory(phone, within)
        if expected_package is not None and before[0]["package"] != expected_package:
            raise ValueError("Open the expected app before capturing its screen.")
        try:
            width, height = phone.window_size()
            if not 1 <= width * height <= 16_000_000:
                raise ValueError()
            frame = phone.screenshot()
        except Exception:
            raise ValueError("Could not capture the phone image. Use the resource list or inspect again.") from None
        if (frame.size != (width, height) or not 1 <= width * height <= 16_000_000
                or _inventory(phone, within) != before):
            raise ValueError("The screen moved or rotated. Capture it again.")
        screen, elements, foreign = before
        boxes = [{"resource": key, "bounds": list(box)} for key, box in elements
                 if 0 <= box[0] < box[2] <= width and 0 <= box[1] < box[3] <= height]
        if not boxes or len(boxes) > 512:
            raise ValueError("This screen has no usable layout. Choose an element from the resource list.")
        code = app_version_code(phone, screen["package"])
        if code is not None:
            screen["version_code"] = code
        verify()
    frame = frame.convert("RGB")
    draw = ImageDraw.Draw(frame)
    for left, top, right, bottom in foreign:
        if right > left and bottom > top:
            draw.rectangle((left, top, right-1, bottom-1), fill="black")
    frame.thumbnail((540, 900))
    data = io.BytesIO()
    frame.save(data, "JPEG", quality=75)
    return {"screen": screen, "layout": {"width": width, "height": height, "elements": boxes,
            "image": "data:image/jpeg;base64," + base64.b64encode(data.getvalue()).decode("ascii")}}


def match(action, screen):
    if action["package"] != screen["package"]:
        return "Wrong app"
    if action.get("within") != screen.get("within"):
        return "Different item container"
    if action.get("within") and screen.get("scope_count") != 1:
        return "Ambiguous item container" if screen.get("scope_count") else "Missing item container"
    supported = action.get("version_range")
    if supported:
        code = screen.get("version_code")
        if code is None:
            return "Unknown app version"
        if not supported[0] <= code <= supported[1]:
            return "Unsupported app version"
    for landmark in action.get("landmarks", []):
        count = screen["resources"].get(landmark, 0)
        if count != 1:
            return "Missing landmark" if not count else "Ambiguous landmark"
    count = sum(screen["resources"].get(key, 0) for key in action["selectors"])
    return "Verified" if count == 1 else "Missing element" if not count else "Ambiguous match"


def version_range(value):
    if (not isinstance(value, list) or len(value) != 2 or any(type(v) is not int for v in value)
            or not 0 <= value[0] <= value[1] < 2**63):
        raise ValueError("Choose a valid inclusive Android version-code range.")
    return value


def replay_fixtures(action):
    return [{"expected": expected, "result": match(action, fixture)}
            for field, expected in (("fixtures", "verified"), ("rejected", "rejected"))
            for fixture in action.get(field, [])]


def _resource_words(resource):
    name = resource.rsplit("/", 1)[-1]
    words = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name).lower().split("_")
    return set(words) - {"", "view", "item", "text", "button", "btn", "icon", "row", "label", "layout", "id"}


def repair_suggestions(action, screen):
    """Offer operator-selectable resource IDs only when all saved examples still agree."""
    if match(action, screen) != "Missing element":
        return []
    prior = set(action["selectors"])
    counts = screen["resources"]
    # Require some independent evidence that this is a previously recorded layout.
    if not any((fixture["resources"].keys() & counts.keys()) - prior for fixture in action["fixtures"]):
        return []
    candidates = []
    for existing in sorted(prior):
        old = _resource_words(existing)
        for resource, count in counts.items():
            if count != 1 or resource in prior or resource in action.get("landmarks", []):
                continue
            new = _resource_words(resource)
            shared = old & new
            if shared and (old <= new or new <= old):
                candidates.append((len(shared) / len(old | new), resource, existing))
    offered = []
    seen = set()
    for _, resource, existing in sorted(candidates, key=lambda value: (-value[0], value[1], value[2])):
        if resource in seen:
            continue
        seen.add(resource)
        try:
            revised = candidate(action, screen, resource, action["name"])
        except ValueError:
            continue
        offered.append({"resource": resource, "previous": existing,
                        "passing_layouts": len(revised["fixtures"]), "rejected_layouts": len(revised.get("rejected", []))})
        if len(offered) == 3:
            break
    return offered


def candidate(previous, screen, resource, name, *, landmark=None, versions=None, reject=False):
    action = deepcopy(previous) if previous else {
        "name": name, "package": screen["package"], "selectors": [], "fixtures": [],
        **({"within":screen["within"]} if screen.get("within") else {})}
    if screen["package"] != action["package"]:
        raise ValueError("Record a layout from this check's Android app.")
    if action.get("within") != screen.get("within"):
        raise ValueError("Use the saved item container for this check.")
    if reject:
        if not previous:
            raise ValueError("Record a passing layout first.")
        rejected = action.setdefault("rejected", [])
        if screen in rejected or len(rejected) >= 24:
            raise ValueError("Choose a new rejected layout, up to 24 per check.")
        if match(action, screen) == "Verified":
            raise ValueError("This screen still passes. Add a distinguishing landmark to a passing layout first.")
        rejected.append(screen)
        return action
    if not isinstance(resource, str) or screen["resources"].get(resource) != 1:
        raise ValueError("Select an element with exactly one match.")
    changed = False
    if landmark:
        if (not isinstance(landmark, str) or landmark == resource or landmark in action["selectors"]
                or screen["resources"].get(landmark) != 1):
            raise ValueError("Choose a separate landmark with exactly one match.")
        landmarks = action.setdefault("landmarks", [])
        if landmark not in landmarks:
            if len(landmarks) >= 8:
                raise ValueError("A screen check supports up to eight landmarks.")
            landmarks.append(landmark)
            changed = True
    if versions is not None:
        versions = version_range(versions)
        changed |= versions != action.get("version_range")
        action["version_range"] = versions
    if resource in action.get("landmarks", []):
        raise ValueError("The target element cannot also be a required landmark.")
    if not changed and resource in action["selectors"] and screen in action["fixtures"]:
        raise ValueError("This resource is already covered.")
    if resource not in action["selectors"]:
        if len(action["selectors"]) >= 24:
            raise ValueError("Create another check for additional selectors.")
        action["selectors"].append(resource)
    if screen not in action["fixtures"]:
        if len(action["fixtures"]) >= 24:
            raise ValueError("Create another check for additional layouts.")
        action["fixtures"].append(screen)
    for index, outcome in enumerate(replay_fixtures(action), 1):
        if (outcome["result"] == "Verified") != (outcome["expected"] == "verified"):
            raise ValueError(f"Layout {index}: {outcome['result']}. The change would break a recorded layout.")
    return action


def checks(doc):
    for step in (doc.get("graph") or {}).get("nodes", doc.get("steps") or []):
        if step.get("type") in ("screen_check", "dk.screen_check"):
            yield step.get("config") or {}


def action_row(s, id_, workspace):
    row = s.get(LibraryItem, id_) if isinstance(id_, str) else None
    if not row or row.kind != "check" or row.workspace_id != workspace:
        raise ValueError("Shared screen check missing in this workspace.")
    return row


def pin(doc, device_id, *, session=None):
    """Apply the installed binding and freeze dependencies into the queued snapshot."""
    from devicekit.services import agent_screens, app_accounts, feed_connections
    app_accounts.require_role(doc)
    agent_screens.validate_bindings(doc, session)
    doc = feed_connections.pin(doc, session)
    bound = (doc.get("template_source") or {}).get("device")
    if bound:
        if device_id and device_id != bound:
            raise ValueError("This copy is bound to a different phone.")
        if any((n.get("config") or {}).get("device_id") not in (None, "", bound)
               for n in (doc.get("graph") or {}).get("nodes", [])):
            raise ValueError("A workflow node overrides this copy's phone.")
        device_id = bound
    from devicekit.services import reader_action
    if not any(True for _ in checks(doc)) and not reader_action.steps(doc, reader_action.SAVE_TYPES):
        return doc, device_id
    doc = deepcopy(doc)
    with (nullcontext(session) if session is not None else session_scope()) as s:
        reader_steps = reader_action.steps(doc, reader_action.SAVE_TYPES)
        if reader_steps:
            row, version, buttons = reader_action.policy(s, doc.get("workspace_id"))
            reader = {"revision": version, "buttons": buttons}
            trial = action_trials.get(s, row.id) if row else None
            if trial:
                reader["trial"] = {"revision": trial["version"], "identity": trial["identity"],
                                   "buttons": row.history[trial["version"]-1]["buttons"]}
            for step in reader_steps:
                step.setdefault("config", {})["_reader"] = reader
        for cfg in checks(doc):
            row = action_row(s, cfg.get("action_id"), doc.get("workspace_id"))
            cfg["revision"] = row.selected
            cfg.pop("trial", None)
            trial = action_trials.get(s, row.id)
            if trial:
                cfg["trial"] = {"revision": trial["version"], "identity": trial["identity"]}
            if doc.get("graph"):
                cfg["critical"] = True
            cfg["workspace"] = row.workspace_id
    return doc, device_id


class ScreenCheckFailed(ValueError):
    def __init__(self, message, evidence):
        super().__init__(message)
        self.evidence = evidence


def execute(client, config, device_id):
    version = action_trials.selected(config, device_id).get("revision")
    with session_scope() as s:
        row = action_row(s, config.get("action_id"), config.get("workspace"))
        if type(version) is not int or not 1 <= version <= len(row.history):
            raise ValueError("Run the saved workflow to pin the check before execution.")
        action = row.history[version - 1]
    from devicekit.services.workflow_screen import observe_action
    with observe_action(device_id, "screen_check", version, action["package"],
                        check_id=config["action_id"], name=action["name"]) as attempt:
        screen = capture(client, device=device_id, within=action.get("within"))
        result = match(action, screen)
        if screen["package"] == action["package"]:
            attempt["version_code"] = screen.get("version_code")
        if result != "Verified":
            attempt["reason"] = result
            evidence = {"check_id": config["action_id"], "revision": version, "result": result,
                        "expected_package": action["package"], "observed_package": screen["package"],
                        "version_code": screen.get("version_code"),
                        **({"within":action["within"],"scope_count":screen["scope_count"]} if action.get("within") else {}),
                        "matches": {key: screen["resources"].get(key, 0) for key in action["selectors"]}}
            raise ScreenCheckFailed(f"{result}. Review {action['name']} v{version} in Phone tasks.", evidence)
        return {"result": result, "action_id": config["action_id"],
                "revision": version, "package": action["package"], "version_code": screen.get("version_code")}
