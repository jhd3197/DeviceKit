import uuid
import time
import logging
import base64
import copy
import json
import threading
from contextlib import contextmanager

from devicekit.db import lock_for_edit, session_scope
from devicekit.models import Automation, AutomationRun, AutomationSchedule
from devicekit.jobs.service import GROUP_SLUG, QUEUE_CONFIG, QUEUE_SLUG, JobService
from devicekit.queue_bus.service import QueueBusService
from devicekit.services import action_results, reader_action, feed_connections, feed_digest, approval_action, phone_readiness
from devicekit.services import run_control, run_limits, run_reviews, workflow_dependencies, workflow_screen
from devicekit.services.run_outcomes import BlockRun, RunOutcome
from devicekit.services import agent_screens, reader_sessions, workflow_checkpoints
from devicekit.services import reader_reminders, selector_repairs

logger = logging.getLogger(__name__)

READER_INPUT = {"item_id": {"type": "select", "label": "Reader item", "required": True,
                            "options": list(reader_action.ITEMS)}}
READER_OUTPUT = action_results.record({"item_id": "string", "before": "string", "after": "string",
                                       "save_taps": "integer", "action_revision": "integer",
                                       "app_version_code": "integer", "would_save": "boolean"},
                                      optional=("app_version_code", "would_save"))
READ_OUTPUT = action_results.record({"item_id": "string", "before": "string", "after": "string", "mark_taps": "integer",
                                     "action_revision": "integer", "app_version_code": "integer", "would_mark_read": "boolean"},
                                    optional=("would_mark_read",))

STEP_TYPES = {
    reader_reminders.ACTION: {
        "label":"Collect Reader reminders", "category":"Sources",
        "config":{"source_id":{"type":"text","label":"Reader reminders connection","required":True}},
        "output_schema":action_results.record({"collected":"integer","would_collect":"integer","already_seen":"integer",
                                               "expired":"integer"},optional=("collected","would_collect")),
    },
    reader_sessions.ACTION: {
        "label": "Check Reader through paired agent", "category": "DeviceKit Reader", "execution_target": "host",
        "config": {**READER_INPUT, "link_id": {"type":"text","label":"Linked installation","required":True},
                   "account_id":{"type":"text","label":"Named Reader profile","required":True},
                   "field":{"type":"select","label":"Item status","options":list(reader_sessions.FIELDS),"required":True}},
        "output_schema": action_results.record({"item_id":"string","state":"string","app_version_code":"integer",
                                                "user_serial":"integer","confirmed":"boolean"}),
    },
    workflow_checkpoints.ACTION: {
        "label": "Wait for operator approval", "category": "Workflow", "execution_target": "host",
        "config": {"expires_minutes": {"type": "number", "label": "Expires after (minutes)", "default": 15}},
    },
    agent_screens.ACTION: {
        "label": "Check paired agent heartbeat", "category": "Verification", "execution_target": "host",
        "config": {"link_id": {"type": "text", "label": "Linked installation", "required": True}},
        "output_schema": action_results.record({"online": "boolean", "last_contact_seconds": "integer",
            "android_user_at_link": "integer", "agent_version_at_link": "integer"}),
    },
    "propose_workflow": {
        "label": "Request approval for a follow-up", "category": "Workflow", "execution_target": "host",
        "config": {
            "workflow_id": {"type": "text", "label": "Follow-up workflow", "required": True},
            "context_mode": {"type": "select", "label": "Review item", "options": ["none", "digest"], "default": "none"},
            "item_source": {"type": "text", "label": "Digest source (when attaching a digest)"},
            "item_digest": {"type": "text", "label": "Digest ID (when attaching a digest)"},
        },
    },
    "collect_feed_items": {
        "label": "Collect feed items", "category": "Sources", "execution_target": "host",
        "config": {"source_id": {"type": "text", "label": "Feed connection ID", "required": True}},
    },
    "prepare_feed_digest": {
        "label": "Prepare a local feed digest", "category": "Sources", "execution_target": "host",
        "config": {"source_id": {"type": "text", "label": "Feed connection ID", "required": True}},
    },
    "reader_ensure_saved": {
        "label": "Save Reader item",
        "category": "DeviceKit Reader",
        "config": READER_INPUT, "output_schema": READER_OUTPUT,
    },
    "reader_check_saved": {
        "label": "Check saved Reader item", "category": "DeviceKit Reader",
        "config": READER_INPUT, "output_schema": READER_OUTPUT,
    },
    "reader_mark_read": {
        "label": "Mark Reader item as read", "category": "DeviceKit Reader", "config": READER_INPUT,
        "output_schema": READ_OUTPUT,
    },
    "reader_check_read": {
        "label": "Check Reader item is read", "category": "DeviceKit Reader", "config": READER_INPUT,
        "output_schema": READ_OUTPUT,
    },
    "device_health_report": {
        "label": "Read phone health", "category": "Verification", "config": {},
        "output_schema": action_results.record({"battery_percent": ["integer", "null"], "charging": ["boolean", "null"],
            "temperature_c": ["number", "null"], "free_bytes": ["integer", "null"], "awake": ["boolean", "null"],
            "locked": ["boolean", "null"], "foreground_confirmed": "boolean", "ready": "boolean"}),
    },
    "screen_check": {
        "label": "Shared screen check",
        "category": "Verification",
        "config": {"action_id": {"type": "text", "label": "Check ID from Phone tasks", "required": True}},
        "output_schema": action_results.record({"result":"string","action_id":"string","revision":"integer",
                                               "package":"string","version_code":["integer","null"]}),
    },
    "tap": {
        "label": "Tap (x, y)",
        "category": "Interaction",
        "config": {
            "x": {"type": "number", "label": "X coordinate", "required": True},
            "y": {"type": "number", "label": "Y coordinate", "required": True},
        },
    },
    "tap_by_text": {
        "label": "Tap by Text",
        "category": "Interaction",
        "config": {
            "text": {"type": "text", "label": "Element text", "required": True},
        },
    },
    "tap_by_resource_id": {
        "label": "Tap by Resource ID",
        "category": "Interaction",
        "config": {
            "resource_id": {"type": "text", "label": "Resource ID", "required": True},
        },
    },
    "swipe": {
        "label": "Swipe",
        "category": "Interaction",
        "config": {
            "direction": {
                "type": "select",
                "label": "Direction",
                "required": True,
                "options": ["up", "down", "left", "right"],
            },
            "duration": {"type": "number", "label": "Duration (ms)", "required": False, "default": 500},
        },
    },
    "type_text": {
        "label": "Type Text",
        "category": "Interaction",
        "config": {
            "text": {"type": "text", "label": "Text to type", "required": True},
        },
    },
    "press_key": {
        "label": "Press Key",
        "category": "Interaction",
        "config": {
            "key": {
                "type": "select",
                "label": "Key",
                "required": True,
                "options": ["home", "back", "enter", "menu", "recent", "volume_up", "volume_down", "power"],
            },
        },
    },
    "open_app": {
        "label": "Open App",
        "category": "Apps",
        "config": {
            "package": {"type": "text", "label": "Package name", "required": True},
        },
    },
    "close_app": {
        "label": "Close App",
        "category": "Apps",
        "config": {
            "package": {"type": "text", "label": "Package name", "required": True},
        },
    },
    "open_url": {
        "label": "Open URL",
        "category": "Apps",
        "config": {
            "url": {"type": "text", "label": "URL", "required": True},
        },
    },
    "wait": {
        "label": "Wait",
        "category": "Timing",
        "config": {
            "delay": {"type": "number", "label": "Delay (ms)", "required": True, "default": 1000},
        },
    },
    "wait_for_element": {
        "label": "Wait for Element",
        "category": "Timing",
        "config": {
            "by": {
                "type": "select",
                "label": "Find by",
                "required": True,
                "options": ["text", "resource_id"],
            },
            "value": {"type": "text", "label": "Value", "required": True},
            "timeout": {"type": "number", "label": "Timeout (ms)", "required": False, "default": 10000},
        },
    },
    "screenshot": {
        "label": "Screenshot",
        "category": "Debug",
        "config": {},
    },
    "assert_element": {
        "label": "Assert Element",
        "category": "Debug",
        "config": {
            "by": {
                "type": "select",
                "label": "Find by",
                "required": True,
                "options": ["text", "resource_id"],
            },
            "value": {"type": "text", "label": "Value", "required": True},
            "timeout": {"type": "number", "label": "Timeout (ms)", "required": False, "default": 5000},
        },
    },
    "adb_shell": {
        "label": "ADB Shell",
        "category": "Debug",
        "config": {
            "command": {"type": "text", "label": "Shell command", "required": True},
        },
    },
    "file_operation": {
        "label": "File Operation",
        "category": "Debug",
        "config": {
            "operation": {"type": "select", "label": "Operation", "required": True, "options": ["push", "pull", "delete"]},
            "local_path": {"type": "text", "label": "Local path (host)", "required": False},
            "remote_path": {"type": "text", "label": "Remote path (device)", "required": True},
        },
    },
    "screenshot_assert": {
        "label": "Screenshot Assert",
        "category": "Visual",
        "config": {
            "baseline_id": {"type": "text", "label": "Baseline ID", "required": False},
            "threshold": {"type": "number", "label": "SSIM threshold (%)", "required": False, "default": 95},
            "use_ai": {"type": "select", "label": "AI diff analysis", "required": False, "options": ["off", "on"], "default": "on"},
        },
    },
    "require_capability": {
        "label": "Require Capability",
        "category": "Control",
        "config": {
            "capability": {"type": "text", "label": "Capability key (e.g. screen_record)", "required": True},
            "mode": {"type": "select", "label": "If missing", "required": False,
                     "options": ["fail", "warn"], "default": "fail"},
        },
    },
}


# ---------------------------------------------------------------------------
# Step dispatch registry
# ---------------------------------------------------------------------------
# Every step type carries an ``execute(client, config, device_id) -> output`` callable so
# core and extension steps run through one path (``_execute_step``) — no ``elif`` chain to
# edit when an extension contributes a step type. Executors are plain module functions
# attached to the metadata entries below; ``get_step_types`` strips the callable before
# serializing the metadata for the AutomationEditor.

def _exec_tap(client, config, device_id):
    x = int(config["x"])
    y = int(config["y"])
    with workflow_screen.android_input(device_id, "tap"):
        client.click(x, y, device_id)
    return f"Tapped ({x}, {y})"


def _check_tap_target(client, config, device_id):
    if "selector_version" in config:
        return selector_repairs.verify_selector(client, config, device_id)
    selector = {"resourceId":config["resource_id"]} if "resource_id" in config else {"text":config["text"]}
    count = getattr(client, "count_ui_matches", None)
    if count is None:
        raise BlockRun("selector_unavailable", "This phone driver cannot count matching controls.")
    matches = count(device_id, **selector)
    if matches == 0:
        raise ValueError("The requested control is absent. No tap was dispatched.")
    if matches != 1:
        raise BlockRun("selector_ambiguous", "Multiple controls match. Choose an item-specific selector before tapping.")
    return {"matches":1}


def _exec_tap_by_text(client, config, device_id):
    text = config["text"]
    if workflow_screen.current_owner_scope():
        _check_tap_target(client, {"text":text}, device_id)
    with workflow_screen.android_input(device_id, "tap_by_text"):
        client.click_by_text(text, device_id)
    return f"Tapped element with text '{text}'"


def _exec_tap_by_resource_id(client, config, device_id):
    rid = config["resource_id"]
    if workflow_screen.current_owner_scope() or "selector_version" in config:
        _check_tap_target(client, config, device_id)
    with workflow_screen.android_input(device_id, "tap_by_resource_id"):
        client.click_by_resource_id(rid, device_id)
    return f"Tapped element '{rid}'"


def _exec_swipe(client, config, device_id):
    direction = config.get("direction", "up")
    duration = int(config.get("duration", 500))
    d = client.get_device(device_id)
    info = d.info
    w = info.get("displayWidth", 1080)
    h = info.get("displayHeight", 1920)
    cx, cy = w // 2, h // 2
    swipe_map = {
        "up": (cx, h * 3 // 4, cx, h // 4),
        "down": (cx, h // 4, cx, h * 3 // 4),
        "left": (w * 3 // 4, cy, w // 4, cy),
        "right": (w // 4, cy, w * 3 // 4, cy),
    }
    coords = swipe_map.get(direction, swipe_map["up"])
    with workflow_screen.android_input(device_id, "swipe"):
        d.swipe(*coords, duration=duration / 1000)
    return f"Swiped {direction}"


def _exec_type_text(client, config, device_id):
    text = config["text"]
    d = client.get_device(device_id)
    with workflow_screen.android_input(device_id, "type_text"):
        d.send_keys(text)
    return f"Typed '{text}'"


def _exec_press_key(client, config, device_id):
    key = config["key"]
    with workflow_screen.android_input(device_id, "press_key"):
        client.press_action(key, device_id)
    return f"Pressed '{key}'"


def _exec_open_app(client, config, device_id):
    package = config["package"]
    d = client.get_device(device_id)
    d.app_start(package)
    return f"Opened {package}"


def _exec_close_app(client, config, device_id):
    package = config["package"]
    client.run_adb_command(f"shell am force-stop {package}", device=device_id)
    return f"Closed {package}"


def _exec_open_url(client, config, device_id):
    url = config["url"]
    client.run_adb_command([
        "shell", "am", "start", "-a", "android.intent.action.VIEW", "-d", url
    ], device=device_id)
    return f"Opened URL {url}"


def _exec_wait(client, config, device_id):
    delay = int(config.get("delay", 1000))
    workflow_screen.wait(delay / 1000)
    return f"Waited {delay}ms"


def _exec_wait_for_element(client, config, device_id):
    if "selector_version" in config:
        selector_repairs.verify_selector(client, config, device_id)
    by = config.get("by", "text")
    value = config["value"]
    timeout = int(config.get("timeout", 10000))
    timeout_secs = timeout / 1000
    if by == "text":
        found = client.exists_by_text(value, device_id, timeout=timeout_secs)
    else:
        found = client.exists_by_resource_id(value, device_id, timeout=timeout_secs)
    if not found:
        raise Exception(f"Element not found by {by}='{value}' within {timeout}ms")
    return f"Found element {by}='{value}'"


def _exec_screenshot(client, config, device_id):
    data = client.take_screenshot(device_id)
    if data:
        return f"Screenshot captured ({len(data)} bytes)"
    raise Exception("Screenshot failed")


def _exec_assert_element(client, config, device_id):
    if "selector_version" in config:
        selector_repairs.verify_selector(client, config, device_id)
    by = config.get("by", "text")
    value = config["value"]
    timeout = int(config.get("timeout", 5000))
    timeout_secs = timeout / 1000
    if by == "text":
        found = client.exists_by_text(value, device_id, timeout=timeout_secs)
    else:
        found = client.exists_by_resource_id(value, device_id, timeout=timeout_secs)
    if not found:
        raise AssertionError(f"Assertion failed: element {by}='{value}' not found")
    return f"Assertion passed: {by}='{value}' exists"


def _exec_adb_shell(client, config, device_id):
    command = config["command"]
    output = client.run_adb_command(f"shell {command}", device=device_id)
    return output or "(no output)"


def _exec_file_operation(client, config, device_id):
    operation = config.get("operation", "push")
    local_path = config.get("local_path", "")
    remote_path = config["remote_path"]
    if operation == "push":
        if not local_path:
            raise ValueError("local_path is required for push operation")
        output = client.run_adb_command(f"push {local_path} {remote_path}", device=device_id)
        return output or f"Pushed {local_path} to {remote_path}"
    elif operation == "pull":
        if not local_path:
            raise ValueError("local_path is required for pull operation")
        output = client.run_adb_command(f"pull {remote_path} {local_path}", device=device_id)
        return output or f"Pulled {remote_path} to {local_path}"
    elif operation == "delete":
        output = client.run_adb_command(f"shell rm -f {remote_path}", device=device_id)
        return output or f"Deleted {remote_path}"
    else:
        raise ValueError(f"Unknown file operation: {operation}")


def _exec_screenshot_assert(client, config, device_id):
    baseline_id = config.get("baseline_id", "")
    threshold = float(config.get("threshold", 95))
    use_ai = config.get("use_ai", "on") == "on"
    screenshot_data = client.take_screenshot(device_id)
    if not screenshot_data:
        raise Exception("Failed to capture screenshot for visual assertion")
    result = client.compare_screenshot(
        screenshot_data, baseline_id=baseline_id,
        threshold=threshold, use_ai=use_ai, device_id=device_id,
    )
    if result.get("passed"):
        return f"Visual assertion passed (SSIM={result.get('ssim', 0):.1f}%, verdict={result.get('verdict', 'pass')})"
    else:
        msg = f"Visual assertion failed (SSIM={result.get('ssim', 0):.1f}%, threshold={threshold}%"
        if result.get("ai_analysis"):
            msg += f", AI: {result['ai_analysis'][:200]}"
        msg += ")"
        raise AssertionError(msg)


def _exec_require_capability(client, config, device_id):
    """Gate a run on a device capability (plan 07). ``fail`` (default) aborts the run when
    the capability is missing; ``warn`` continues with a note. Fleet-level "skip the device"
    is achieved upstream by targeting with an FQL ``can.*`` filter."""
    cap = config["capability"]
    mode = (config.get("mode") or "fail").lower()
    caps = {}
    if hasattr(client, "get_agent_capabilities"):
        caps = client.get_agent_capabilities(device_id) or {}
    if bool(caps.get(cap)):
        return f"Capability '{cap}' present"
    msg = f"Device '{device_id}' lacks required capability '{cap}'"
    if mode == "warn":
        return f"WARN: {msg} (continuing)"
    raise ValueError(msg)


def _exec_screen_check(client, config, device_id):
    from devicekit.services.screen_actions import execute
    return execute(client, config, device_id)


_CORE_EXECUTORS = {
    reader_sessions.ACTION: reader_sessions.check,
    reader_reminders.ACTION: reader_reminders.collect,
    workflow_checkpoints.ACTION: workflow_checkpoints.direct,
    agent_screens.ACTION: agent_screens.check,
    "propose_workflow": approval_action.propose,
    "collect_feed_items": feed_connections.collect,
    "prepare_feed_digest": feed_digest.prepare,
    "reader_ensure_saved": reader_action.ensure_saved,
    "reader_check_saved": reader_action.check_saved,
    "reader_mark_read": reader_action.mark_read,
    "reader_check_read": reader_action.check_read,
    "device_health_report": phone_readiness.health_report,
    "screen_check": _exec_screen_check,
    "tap": _exec_tap,
    "tap_by_text": _exec_tap_by_text,
    "tap_by_resource_id": _exec_tap_by_resource_id,
    "swipe": _exec_swipe,
    "type_text": _exec_type_text,
    "press_key": _exec_press_key,
    "open_app": _exec_open_app,
    "close_app": _exec_close_app,
    "open_url": _exec_open_url,
    "wait": _exec_wait,
    "wait_for_element": _exec_wait_for_element,
    "screenshot": _exec_screenshot,
    "assert_element": _exec_assert_element,
    "adb_shell": _exec_adb_shell,
    "file_operation": _exec_file_operation,
    "screenshot_assert": _exec_screenshot_assert,
    "require_capability": _exec_require_capability,
}

# Attach each executor to its metadata entry, making STEP_TYPES the dispatch registry.
for _type_name, _executor in _CORE_EXECUTORS.items():
    STEP_TYPES[_type_name]["execute"] = _executor

for _kind, _handler, _description in (
    (reader_sessions.ACTION, reader_sessions.check, "Ask the paired phone for the selected item's current Reader status."),
    (reader_reminders.ACTION, reader_reminders.rehearse, "Count active reminders in the named Reader profile without adding them to the source."),
    (workflow_checkpoints.ACTION, workflow_checkpoints.rehearse, "Preview the approval step and rehearse the remaining actions."),
    (agent_screens.ACTION, agent_screens.check, "Read the enrolled installation's latest heartbeat."),
    ("propose_workflow", approval_action.rehearse, "Preview the follow-up request without creating an approval."),
    ("collect_feed_items", feed_connections.rehearse, "Read the configured feed and count new items without adding them to the inbox."),
    ("prepare_feed_digest", feed_digest.rehearse, "Count up to 20 recent inbox items without saving a digest."),
    ("reader_ensure_saved", reader_action.rehearse_save, "Open the item and inspect its saved state and save button."),
    ("reader_check_saved", reader_action.check_saved, "Open Reader and verify the selected item is already saved."),
    ("reader_mark_read", reader_action.rehearse_read, "Read the selected Reader item's read marker without changing it."),
    ("reader_check_read", reader_action.check_read, "Open Reader and verify the selected item is already read."),
    ("device_health_report", phone_readiness.health_report, "Read Android battery, storage and screen readiness."),
    ("screen_check", _exec_screen_check, "Read the current screen and match the shared check."),
    ("assert_element", _exec_assert_element, "Look for the configured element on the screen."),
    ("wait_for_element", _exec_wait_for_element, "Wait for the configured element without touching the screen."),
    ("tap_by_text", lambda client, config, device: _check_tap_target(client, {"text":config["text"]}, device),
     "Count controls with the selected text without tapping."),
    ("tap_by_resource_id", _check_tap_target, "Verify one matching control without tapping it."),
    ("require_capability", _exec_require_capability, "Read the phone's reported capabilities."),
    ("wait", lambda *_: "Timing step omitted during rehearsal.", "Skip the configured delay."),
):
    STEP_TYPES[_kind].update(rehearse=_handler, rehearsal_description=_description)


class AutomationMixin:
    _active_runs = {}  # run_id -> cancel_event (ephemeral: live cancel handles)
    _recording_sessions = {}  # session_id -> {device_id, actions, started_at}
    _ext_step_types = {}  # type_name -> spec (contributed by extensions; overlays STEP_TYPES)

    # ---------------------------------------------------------------
    # Step-type dispatch registry
    # ---------------------------------------------------------------
    def step_type_registry(self):
        """Merged view of core + extension step types (entries include ``execute``)."""
        if self._ext_step_types:
            return {**STEP_TYPES, **self._ext_step_types}
        return STEP_TYPES

    def get_step_types(self):
        """Metadata for the AutomationEditor — the ``execute`` callable is stripped so the
        registry serializes cleanly to JSON."""
        out = {}
        for name, spec in self.step_type_registry().items():
            out[name] = {k: v for k, v in spec.items() if k not in ("execute", "prepare", "rehearse", "prepare_rehearsal")}
        return out

    def register_step_type(self, type_name, spec):
        """Register (or replace) an extension-contributed step type. ``spec`` is the same
        metadata shape as ``STEP_TYPES`` entries plus a required ``execute`` callable
        ``execute(client, config, device_id) -> output``."""
        if "execute" not in spec or not callable(spec["execute"]):
            raise ValueError(f"Step type '{type_name}' must provide an 'execute' callable")
        if "prepare" in spec and not callable(spec["prepare"]):
            raise ValueError(f"Step type '{type_name}' has an invalid precondition")
        if "output_schema" in spec:
            action_results.check_schema(spec["output_schema"])
            spec = {**spec, "output_schema": copy.deepcopy(spec["output_schema"])}
        if "rehearse" in spec and (not callable(spec["rehearse"]) or not isinstance(spec.get("rehearsal_description"), str)
                                   or not spec["rehearsal_description"].strip()):
            raise ValueError(f"Step type '{type_name}' needs a rehearsal handler and description")
        if "prepare_rehearsal" in spec and (not callable(spec["prepare_rehearsal"]) or "rehearse" not in spec):
            raise ValueError(f"Step type '{type_name}' has an invalid rehearsal precondition")
        self._ext_step_types[type_name] = spec
        logger.info(f"Registered extension step type '{type_name}'")

    def unregister_step_type(self, type_name):
        """Remove an extension-contributed step type (used on disable/uninstall)."""
        self._ext_step_types.pop(type_name, None)

    # ---------------------------------------------------------------
    # Automation CRUD
    # ---------------------------------------------------------------
    def create_automation(self, name, description="", steps=None, tags=None,
                          workspace_id=None, graph=None, template_source=None, account_role=None, *, automation_id=None):
        from devicekit.services.app_accounts import portable_role
        account_role = portable_role({"account_role": account_role})
        now = time.time()
        with session_scope() as s:
            automation = Automation(
                id=automation_id or str(uuid.uuid4()),
                name=name,
                description=description,
                steps=steps or [],
                tags=tags or [],
                created_at=now,
                updated_at=now,
                workspace_id=workspace_id,   # born-in-workspace (plan 20 part 4); None = global
                graph=graph,                 # plan 22: a tramo WorkflowDoc, or None (linear)
                template_source=template_source,
                account_role=account_role,
            )
            s.add(automation)
            s.flush()
            result = automation.to_dict()
        logger.info(f"Created automation '{name}' ({result['id']})")
        return result

    def get_automation(self, automation_id):
        with session_scope() as s:
            automation = s.get(Automation, automation_id)
            return automation.to_dict() if automation else None

    def list_automations(self, workspace_id=None):
        """List automations, narrowed to a workspace when one is active. With no workspace
        context (``workspace_id=None``) the query is unchanged (plan 20 part 4, narrow-only)."""
        from devicekit.services.workspace import scope_query
        with session_scope() as s:
            q = scope_query(s.query(Automation), Automation, workspace_id)
            return [a.to_dict() for a in q.all()]

    def update_automation(self, automation_id, updates):
        from devicekit.workflow.ordered import apply_order, editing_row
        with session_scope() as s:
            automation = editing_row(s, automation_id, updates.get("fingerprint"))
            if not automation:
                return None
            if automation.graph is not None and "steps" in updates:
                automation.graph = apply_order(automation.to_dict(), updates["steps"])
            for key in ("name", "description", "steps", "tags"):
                if key in updates:
                    setattr(automation, key, updates[key])
            automation.updated_at = time.time()
            s.flush()
            return automation.to_dict()

    def delete_automation(self, automation_id):
        with session_scope() as s:
            automation = s.get(Automation, automation_id)
            if not automation:
                return False
            s.delete(automation)
        # Drop trigger infrastructure the graph may have materialized (plan 22 part 4).
        if hasattr(self, "_cleanup_automation_triggers"):
            self._cleanup_automation_triggers(automation_id)
        logger.info(f"Deleted automation {automation_id}")
        return True

    # ---------------------------------------------------------------
    # Execution
    # ---------------------------------------------------------------
    def execute_automation(self, automation_id, device_id, self_heal=False,
                           trigger_type="manual", trigger=None, expected_fingerprint=None, snapshot=None,
                           *, occurrence=None):
        """Create a run record and enqueue an ``automation.run`` job that executes it.

        Formerly this spawned a raw daemon thread; now the run is durable work on the job
        system — it survives a restart with a coherent status, can be retried, and appears in
        the jobs list. The step loop itself is unchanged; it just runs inside the job handler
        (``_job_run_automation``) on a bounded worker pool. Returns the queued run record
        immediately so the API still responds 201 without blocking.

        ``trigger_type``/``trigger`` record what started the run (plan 22 part 4 —
        webhook/cron/event/fanout callers pass theirs through ``enqueue_run``)."""
        automation = snapshot or self.get_automation(automation_id)
        if not automation:
            raise ValueError(f"Automation {automation_id} not found")

        if expected_fingerprint is not None:
            from devicekit.services.template_catalog import ReviewChanged, fingerprint
            if fingerprint(automation) != expected_fingerprint:
                raise ReviewChanged("The automation changed. Reload and review the saved workflow before running it.")

        # Graph automations (plan 22) run on the workflow engine; every caller of this
        # method (routes, MCP actions, schedules) funnels through without changes.
        from devicekit.services.screen_actions import pin
        if snapshot is not None:
            current = self.get_automation(automation_id)
            if not current:
                raise ValueError("Workflow no longer exists.")
            automation = {**automation, "phone_assignment": current.get("phone_assignment"),
                          "execution_limits": current.get("execution_limits")}
        device_id = workflow_screen.target(automation, device_id)
        repair_draft = selector_repairs.draft_signature(automation) if self_heal and trigger_type == "manual" and not automation.get("graph") else None
        automation, device_id = pin(automation, device_id)
        definitions = automation.get("_child_revisions")
        if definitions is None:
            definitions = workflow_dependencies.collect(automation, self.get_automation)
        children = workflow_dependencies.pin_actions(definitions)
        return self._queue_snapshot(automation, device_id, trigger_type, trigger, self_heal, children, [],
                                    occurrence=occurrence, repair_draft=repair_draft)

    def _queue_snapshot(self, automation, device_id, trigger_type, trigger, self_heal, children, ancestors,
                        *, rehearsal=None, occurrence=None, approval=None, parent_budget=None, repair_draft=None):
        automation = approval_action.pin(self, automation)
        children = {key: approval_action.pin(self, doc) for key, doc in children.items()}
        automation_id = automation["id"]
        trigger_record = {"type": trigger_type}
        if repair_draft:
            trigger_record["repair_draft"] = repair_draft
        workflow_checkpoints.validate_queue(self, automation, children, device_id, trigger_record)
        if rehearsal is not None:
            trigger_record["rehearsal"] = rehearsal
        if approval is not None:
            trigger_record["approval"] = {"id": approval.request_id, "fingerprint": approval.fingerprint}
        if trigger is not None:
            trigger_record["payload"] = trigger
        run_id = occurrence.run_id(automation_id) if occurrence else str(uuid.uuid4())
        if approval is not None:
            run_id = str(uuid.uuid5(uuid.NAMESPACE_URL, "devicekit/approval/" + approval.request_id))
        payload = workflow_dependencies.job_payload(automation, children, device_id, run_id, trigger_record,
            graph_enabled=hasattr(self, "_job_run_graph"), self_heal=self_heal, ancestors=ancestors)
        graph = payload.get("graph")
        # Publish the history row, immutable job payload and delivery pointer together.
        QueueBusService.ensure_queue(GROUP_SLUG, QUEUE_SLUG, config=QUEUE_CONFIG)
        with session_scope() as s:
            from devicekit.services import phone_operations
            admission = phone_operations.admission(s, lock=True)
            if approval is not None and not approval.reserve(s, self, run_id, admission):
                return None
            skip = None
            if occurrence:
                existing = s.get(AutomationRun, run_id)
                if existing:
                    return existing.to_dict() if occurrence.cron_job_id else None
                if not occurrence.claim(s, automation):
                    return None
                trigger_record["planned_at"] = occurrence.planned_at
                if occurrence.calendar:
                    from devicekit.services.workflow_calendar import start_outcome
                    trigger_record["calendar"] = occurrence.calendar
                    skip = start_outcome(trigger_record, time.time())
                    if (not skip and occurrence.calendar.get("overlap") == "skip"
                            and s.query(AutomationRun.id).filter_by(automation_id=automation_id)
                            .filter(AutomationRun.status.in_(("queued", "running", workflow_checkpoints.WAITING))).first()):
                        skip = {"code": "schedule_overlap", "message": "A run of this workflow is already active."}
            if admission["generation"]:
                trigger_record["admission_generation"] = admission["generation"]
            row = AutomationRun(id=run_id, automation_id=automation_id,
                                automation_name=automation.get("name", ""), device_id=device_id,
                                owner_scope=run_reviews.owner_scope(automation.get("workspace_id")),
                                status="queued", started_at=time.time(), self_heal=self_heal,
                                total_steps=len(graph["nodes"] if graph else payload["steps"]),
                                trigger=trigger_record, kind="graph" if graph else "linear")
            s.add(row)
            if admission["paused"]:
                row.status = "blocked"
                row.finished_at = time.time()
                trigger_record["outcome"] = {"code": "admission_paused",
                                             "message": "New work is paused on this host."}
                return row.to_dict()
            if skip:
                row.status = "skipped"
                row.finished_at = time.time()
                trigger_record["outcome"] = skip
                return row.to_dict()
            row.budget_id = parent_budget or run_id
            s.flush()
            if not parent_budget:
                run_limits.create(s, run_id, automation)
            JobService.enqueue("automation.run_graph" if graph else "automation.run", payload=payload,
                               max_attempts=1, owner_type="automation_run", owner_id=run_id, session=s)
            return row.to_dict()

    def _job_run_automation(self, job):
        """Job handler for ``automation.run`` — drives one run's step loop to completion.

        Registered by JobsMixin. Honors a cancel requested before pickup, serializes per
        device, and never raises for a normal step failure (that's a ``failed`` run, a
        succeeded job). Returns a compact summary as the job result."""
        payload = job.get("payload", {})
        run_id = payload.get("run_id")
        device_id = payload.get("device_id")
        steps = payload.get("steps") or []
        self_heal = payload.get("self_heal", False)
        if not run_id:
            return {"error": "missing run_id"}

        run_record, claimed = run_control.claim(run_id, payload.get("continuation"))
        if not run_record:
            return {"skipped": "run record missing"}
        if not claimed:
            # Cancelled, or reconciled-as-failed on a prior restart — do not re-run.
            return {"skipped": run_record.get("status")}

        run_record["self_heal"] = self_heal
        cancel_event = run_control.Cancellation(run_id)
        self._active_runs[run_id] = cancel_event

        try:
            with run_limits.using(run_record), workflow_screen.run_scope(self, run_record, cancel_event):
                if cancel_event.is_set():
                    run_record.update({"status": "cancelled", "finished_at": time.time()})
                    self._save_run(run_record)
                    return {"run_id": run_id, "status": "cancelled"}
                self._run_automation_steps(run_record, steps, device_id, cancel_event)
        except RunOutcome as outcome:
            outcome.finish(run_record)
            self._save_run(run_record)
        except Exception as e:
            logger.error(f"Automation run {run_id} crashed: {e}")
            run_record.update({"status": "cancelled" if cancel_event.is_set() else "failed",
                               "finished_at": time.time(), "error": str(e)})
            self._save_run(run_record)
            self._notify_run_failed(run_record, run_record.get("current_step_index", 0),
                                    None, str(e))
        finally:
            if self._active_runs.get(run_id) is cancel_event:
                self._active_runs.pop(run_id, None)

        final = self.get_automation_run(run_id)
        return {
            "run_id": run_id,
            "status": final.get("status") if final else None,
            "completed_steps": final.get("completed_steps") if final else None,
        }

    def _run_automation_steps(self, run_record, steps, device_id, cancel_event):
        resumed = (run_record.get("trigger") or {}).get("resume_approval")
        step_results = list(run_record.get("step_results") or []) if resumed else []
        completed = len(step_results)
        variables = {}  # run-scoped variables captured via step config `store_as`
        self_heal_enabled = run_record.get("self_heal", False)

        for idx, step in enumerate(steps[completed:], start=completed):
            if cancel_event.is_set():
                run_record.update({
                    "status": "cancelled",
                    "finished_at": time.time(),
                    "completed_steps": completed,
                    "current_step_index": idx,
                    "step_results": step_results,
                })
                self._save_run(run_record)
                self._active_runs.pop(run_record["id"], None)
                return

            run_record["current_step_index"] = idx

            start_ts = time.time()
            result = {
                "step_id": step.get("id", str(idx)),
                "step_type": step.get("type", "unknown"),
                "label": step.get("label", ""),
                "status": "running",
                "output": None,
                "error": None,
                "duration_ms": 0,
            }

            try:
                run_limits.consume("attempts")
                if step.get("type") == workflow_checkpoints.ACTION and not run_record["trigger"].get("rehearsal"):
                    spec = workflow_screen.registered_spec(self, workflow_checkpoints.ACTION)
                    if not workflow_checkpoints.is_builtin(self, workflow_checkpoints.ACTION, spec):
                        raise BlockRun("approval_changed", "The registered approval step changed.")
                    workflow_checkpoints.suspend(self, run_record, idx, result, (step.get("config") or {}).get("expires_minutes", 15))
                    return
                output = self._execute_step(step, device_id, variables=variables,
                                            trigger=(run_record.get("trigger") or {}).get("payload"))
                run_limits.check_deadline()
                elapsed = int((time.time() - start_ts) * 1000)
                result["status"] = "completed"
                result["output"] = str(output) if output else None
                if self.step_type_registry().get(step["type"], {}).get("output_schema"):
                    result["result"] = output
                if step["type"] in ("prepare_feed_digest", approval_action.ACTION):
                    result["output"] = json.dumps(output)
                result["duration_ms"] = elapsed
                self._store_step_var(variables, step, output)
                completed += 1
            except RunOutcome as outcome:
                result.update(status=outcome.status, output=str(outcome),
                              duration_ms=int((time.time() - start_ts) * 1000))
                run_record["step_results"] = [*step_results, result, *[
                    {"step_id": rest.get("id", ""), "step_type": rest.get("type", ""),
                     "label": rest.get("label", ""), "status": "skipped", "duration_ms": 0}
                    for rest in steps[idx + 1:]
                ]]
                raise
            except workflow_screen.ScreenStopped as e:
                result.update(status="failed", error=str(e), duration_ms=int((time.time() - start_ts) * 1000))
                run_record["step_results"] = [*step_results, result]
                raise
            except Exception as e:
                error_str = str(e)
                step_type = step.get("type", "")

                if self_heal_enabled and step_type in selector_repairs.TYPES and run_record["trigger"].get("repair_draft"):
                    try:
                        proposal = selector_repairs.propose(self, step, device_id)
                    except RunOutcome as outcome:
                        result.update(status=outcome.status, output=str(outcome))
                        run_record["step_results"] = [*step_results, result]
                        raise
                    except workflow_screen.ScreenStopped:
                        raise
                    except Exception:
                        proposal = None
                    if proposal:
                        result.update(status="blocked", selector_proposal=proposal,
                                      duration_ms=int((time.time() - start_ts) * 1000))
                        run_record["step_results"] = [*step_results, result, *[
                            {"step_id":s.get("id", ""), "step_type":s["type"], "label":s.get("label", ""),
                             "status":"skipped","duration_ms":0} for s in steps[idx + 1:]
                        ]]
                        raise BlockRun("selector_review", "Review the proposed selector before changing the saved draft.")

                elapsed = int((time.time() - start_ts) * 1000)
                result["status"] = "failed"
                result["error"] = error_str
                result["duration_ms"] = elapsed
                if step_type == "screen_check":
                    result["check_id"] = step["config"]["action_id"]
                    result["revision"] = step["config"]["revision"]
                    if getattr(e, "evidence", None):
                        result["screen_evidence"] = e.evidence
                        result["revision"] = e.evidence["revision"]
                else:
                    # Best-effort screenshot capture on failure
                    try:
                        screenshot_data = self.take_screenshot(device_id)
                        if screenshot_data:
                            result["failure_screenshot"] = base64.b64encode(screenshot_data).decode('ascii')
                    except Exception:
                        pass
                    # Auto-generate debug bundle on failure
                    try:
                        bundle = self.generate_debug_bundle(
                            device_id,
                            trigger='automation_failure',
                            context={
                                'automation_id': run_record.get('automation_id'),
                                'automation_name': run_record.get('automation_name'),
                                'run_id': run_record.get('id'),
                                'step_index': idx,
                                'step_type': step.get('type', ''),
                                'step_label': step.get('label', ''),
                                'error': error_str,
                            },
                        )
                        result["debug_bundle_id"] = bundle.get('id')
                        logger.info(f"Auto-generated debug bundle {bundle.get('id')} for failed step {idx}")
                    except Exception as bundle_err:
                        logger.warning(f"Failed to generate debug bundle: {bundle_err}")
                step_results.append(result)
                # Mark remaining steps as skipped
                for remaining in steps[idx + 1:]:
                    step_results.append({
                        "step_id": remaining.get("id", ""),
                        "step_type": remaining.get("type", "unknown"),
                        "label": remaining.get("label", ""),
                        "status": "skipped",
                        "output": None,
                        "error": None,
                        "duration_ms": 0,
                    })
                run_record.update({
                    "status": "failed",
                    "finished_at": time.time(),
                    "completed_steps": completed,
                    "current_step_index": idx,
                    "step_results": step_results,
                    "error": error_str,
                })
                self._save_run(run_record)
                self._notify_run_failed(run_record, idx, step, error_str)
                self._active_runs.pop(run_record["id"], None)
                return
            step_results.append(result)
            run_record["completed_steps"] = completed
            run_record["step_results"] = step_results
            self._save_run(run_record)

        run_record.update({
            "status": "completed",
            "finished_at": time.time(),
            "completed_steps": completed,
            "current_step_index": len(steps),
            "step_results": step_results,
        })
        self._save_run(run_record)
        self._active_runs.pop(run_record["id"], None)

    def _execute_step(self, step, device_id, variables=None, trigger=None):
        step_type = step.get("type")
        config = step.get("config", {})
        # Run-scoped variables: interpolate {{name}} placeholders in the step config against
        # values captured by earlier steps (via their config's ``store_as``). Additive — a
        # config with no placeholders is returned unchanged.
        from devicekit.workflow.template import render_linear_config
        config = render_linear_config(config, variables, trigger)

        spec = workflow_screen.registered_spec(self, step_type)
        if spec is None:
            raise ValueError(f"Unknown step type: {step_type}")
        executor = spec.get("execute")
        if executor is None or not callable(executor):
            raise ValueError(f"Step type '{step_type}' has no executor")
        return workflow_screen.execute_registered(self, spec, step_type, config, device_id)

    @staticmethod
    def _store_step_var(variables, step, output):
        """If a step's config declares ``store_as``, capture its output into the run's
        variable bag so later steps can reference it as ``{{name}}``.

        Scalars store verbatim as ``str(output)`` (unchanged). A **structured** output (dict or
        list — e.g. ``serp_search``'s ``{results: [...]}``) is stored as JSON under ``{name}``,
        and, for a dict, each scalar top-level value is also exposed as ``{name}_{key}`` so an
        automation can chain on it (``{{serp_device_id}}``); a ``{results:[{url:...}]}`` shape
        additionally yields ``{name}_top_url`` — the "open first result" primitive. The run's
        ``{{name}}`` interpolation is flat-string only, so these derived keys are how structured
        data becomes referenceable without a nested-path variable system."""
        import json as _json

        name = (step.get("config") or {}).get("store_as")
        if not name:
            return
        name = str(name)
        if isinstance(output, dict):
            try:
                variables[name] = _json.dumps(output, default=str)
            except Exception:
                variables[name] = str(output)
            for key, val in output.items():
                if isinstance(val, (str, int, float, bool)):
                    variables[f"{name}_{key}"] = str(val)
            results = output.get("results")
            if (isinstance(results, list) and results
                    and isinstance(results[0], dict) and results[0].get("url")):
                variables[f"{name}_top_url"] = str(results[0]["url"])
        elif isinstance(output, list):
            try:
                variables[name] = _json.dumps(output, default=str)
            except Exception:
                variables[name] = str(output)
        else:
            variables[name] = "" if output is None else str(output)

    # ---------------------------------------------------------------
    # Run management
    # ---------------------------------------------------------------
    def cancel_automation_run(self, run_id):
        if workflow_checkpoints.cancel(run_id):
            return True
        job_id = self._find_run_job(run_id)
        if job_id:
            job = JobService.cancel(job_id)
            if not job or job["status"] != "cancelled":
                return False
        else:
            # Legacy records may predate the durable job pointer.
            with session_scope() as s:
                lock_for_edit(s, s.query(AutomationRun).filter_by(id=run_id)).one_or_none()
                if not run_control.request(s, run_id, orphaned=run_id not in self._active_runs):
                    return False
        event = self._active_runs.get(run_id)
        if event:
            event.set()
        return True

    # ---------------------------------------------------------------
    # Notification producer hooks (plan 06). Best-effort — a notification problem must
    # never affect a run. ``notify_event`` is provided by NotificationsMixin on the
    # composite and is itself exception-safe; the hasattr guard keeps AutomationMixin
    # usable in isolation (tests compose a bare subset).
    # ---------------------------------------------------------------
    def _notify_run_failed(self, run_record, step_index, step, error):
        if not hasattr(self, "notify_event"):
            return
        self.notify_event(
            "automation.run.failed",
            data={
                "automation_name": run_record.get("automation_name") or "automation",
                "automation_id": run_record.get("automation_id"),
                "run_id": run_record.get("id"),
                "device_id": run_record.get("device_id"),
                "step_index": step_index,
                "step_type": (step or {}).get("type", "") if step else "",
                "error": (error or "")[:300],
            },
            subject_type="automation_run", subject_id=run_record.get("id"),
            recipient=run_record.get("owner_scope") if (run_record.get("owner_scope") or "").startswith("workspace:") else "default")


    def _find_run_job(self, run_id):
        """Locate the ``automation.run`` job for a run (in-memory map lost after a restart)."""
        jobs = JobService.list(owner_type="automation_run", owner_id=run_id, limit=1)
        return jobs[0]["id"] if jobs else None

    def _save_run(self, run_record):
        """Upsert an automation-run row from the live in-memory record. Called at
        creation and after every step/terminal transition so polling and restart both
        see current progress."""
        with session_scope() as s:
            row = lock_for_edit(s, s.query(AutomationRun).filter_by(id=run_record["id"])).one_or_none()
            if not row:
                row = AutomationRun(id=run_record["id"])
                parent = s.get(Automation, run_record["automation_id"]) if run_record.get("automation_id") else None
                if parent:
                    row.owner_scope = run_reviews.owner_scope(parent.workspace_id)
                s.add(row)
            row.automation_id = run_record.get("automation_id")
            row.automation_name = run_record.get("automation_name", "")
            row.device_id = run_record.get("device_id")
            if row.cancel_requested_at is not None and run_record.get("status") == "completed":
                run_record["status"] = "cancelled"
            row.status = run_record.get("status")
            row.started_at = run_record.get("started_at")
            row.finished_at = run_record.get("finished_at")
            row.total_steps = run_record.get("total_steps", 0)
            row.completed_steps = run_record.get("completed_steps", 0)
            row.current_step_index = run_record.get("current_step_index", 0)
            row.step_results = run_record.get("step_results", [])
            row.error = run_record.get("error")
            row.self_heal = run_record.get("self_heal", False)
            row.kind = run_record.get("kind", "linear")
            row.trigger = run_record.get("trigger")
            if (row.status in ("failed", "cancelled", "blocked") and (row.trigger or {}).get("needs_review")
                    and row.review_state is None):
                row.review_state = "open"

    def get_automation_run(self, run_id):
        with session_scope() as s:
            run = s.get(AutomationRun, run_id)
            return run.to_dict() if run else None

    def list_automation_runs(self, automation_id=None, device_id=None, limit=50, owner_scope=None, *, compact=False, offset=0):
        with session_scope() as s:
            q = s.query(AutomationRun)
            if owner_scope is not None:
                q = q.filter_by(owner_scope=owner_scope)
            if automation_id:
                q = q.filter(AutomationRun.automation_id == automation_id)
            if device_id:
                q = q.filter(AutomationRun.device_id == device_id)
            q = q.order_by(AutomationRun.started_at.desc(), AutomationRun.id.desc()).offset(offset).limit(limit)
            if compact:
                fields = (AutomationRun.id, AutomationRun.automation_id, AutomationRun.automation_name,
                          AutomationRun.device_id, AutomationRun.status, AutomationRun.started_at, AutomationRun.finished_at)
                return [dict(row._mapping) for row in q.with_entities(*fields)]
            return [r.to_dict() for r in q.all()]

    # ---------------------------------------------------------------
    # Recording
    # ---------------------------------------------------------------
    def start_recording(self, device_id, *, owner=None, pin=False):
        session_id = str(uuid.uuid4())
        connection = workflow_screen._connection(self, device_id) if pin else None
        if pin and not connection:
            raise workflow_screen.ScreenUnavailable("Reconnect and authorize this phone before recording.")
        session = {
            "id": session_id,
            "device_id": device_id,
            "actions": [],
            "started_at": time.time(),
            "_owner": owner, "_connection":connection, "_lock":threading.Lock(), "_requests":{},
        }
        self._recording_sessions[session_id] = session
        logger.info(f"Started recording session {session_id} for device {device_id}")
        return {key:value for key,value in session.items() if not key.startswith("_")}

    @contextmanager
    def recording_session(self, session_id, owner):
        session = self._recording_sessions.get(session_id)
        if session is None or session["_owner"] != owner:
            raise LookupError("Unknown recording session.")
        with session["_lock"]:
            if self._recording_sessions.get(session_id) is not session:
                raise LookupError("This recording has finished.")
            yield session

    def stop_recording(self, session_id, *, owner=None):
        with self.recording_session(session_id, owner) as session:
            steps = self._recorded_steps(session)
            self._recording_sessions.pop(session_id)
        return steps

    def _recorded_steps(self, session):
        return [step for n, action in enumerate(session["actions"]) if (step := self._action_to_step(action, n))]

    def finish_recording(self, session_id, owner, name):
        """Retrying a lost finish response returns this actor's already saved draft."""
        key = str(uuid.uuid5(uuid.NAMESPACE_URL, json.dumps(["devicekit-recording", owner, session_id])))
        try:
            with self.recording_session(session_id, owner) as session:
                steps = self._recorded_steps(session)
                if steps:
                    self.create_automation(name, description="Recorded from device " + session["device_id"],
                                           steps=steps, tags=["recorded"], workspace_id=owner[0], automation_id=key)
                self._recording_sessions.pop(session_id)
                return {"automation_id":key if steps else None,"count":len(steps)}
        except LookupError:
            saved = self.get_automation(key)
            if not saved or saved["workspace_id"] != owner[0]:
                raise
            return {"automation_id":key,"count":len(saved["steps"])}

    def record_action(self, session_id, action, *, owner=None):
        with self.recording_session(session_id, owner) as session:
            if len(session["actions"]) >= 512:
                raise ValueError("Finish this recording before adding more steps.")
            session["actions"].append({**action,"recorded_at":time.time()})
            return len(session["actions"])

    def _action_to_step(self, action, index):
        action_type = action.get("type")
        step = {
            "id": str(uuid.uuid4()),
            "order": index,
        }
        if action_type == "tap_by_resource_id":
            step["type"] = action_type
            step["label"] = "Tap " + action["resource_id"].rsplit("/",1)[-1]
            step["config"] = {"resource_id":action["resource_id"],"selector_version":action["selector_version"]}
        elif action_type == "tap":
            step["type"] = "tap"
            step["label"] = f"Tap ({action.get('x')}, {action.get('y')})"
            step["config"] = {"x": action.get("x", 0), "y": action.get("y", 0)}
        elif action_type == "swipe":
            step["type"] = "swipe"
            direction = action.get("direction", "up")
            step["label"] = f"Swipe {direction}"
            step["config"] = {
                "direction": direction,
                "duration": action.get("duration", 500),
            }
        elif action_type == "press":
            step["type"] = "press_key"
            key = action.get("key", "home")
            step["label"] = f"Press {key}"
            step["config"] = {"key": key}
        elif action_type == "type_text":
            step["type"] = "type_text"
            step["label"] = f"Type '{action.get('text', '')}'"
            step["config"] = {"text": action.get("text", "")}
        else:
            return None
        return step

    # ---------------------------------------------------------------
    # Scheduling
    # ---------------------------------------------------------------
    def create_schedule(self, automation_id, device_id, interval_minutes, enabled=True):
        from devicekit.services.schedule_occurrences import interval_options
        interval_minutes = interval_options({"interval_minutes": interval_minutes, "device_id": device_id,
                                              "enabled": enabled})["interval_minutes"]
        automation = self.get_automation(automation_id)
        if not automation:
            raise ValueError(f"Automation {automation_id} not found")
        now = time.time()
        with session_scope() as s:
            from devicekit.services.activation import bind_manual_trigger
            row = s.get(Automation, automation_id)
            workflow_screen.target(row.to_dict(), device_id)
            if (row.template_source or {}).get("device") not in (None, device_id):
                raise ValueError("Interval must use the phone bound to this copy.")
            if enabled:
                bind_manual_trigger(row)
            schedule = AutomationSchedule(
                id=str(uuid.uuid4()),
                automation_id=automation_id,
                automation_name=automation.get("name", ""),
                device_id=device_id,
                interval_minutes=interval_minutes,
                enabled=enabled,
                last_run_at=None,
                next_run_at=now + interval_minutes * 60,
                created_at=now,
            )
            s.add(schedule)
            s.flush()
            result = schedule.to_dict()
        logger.info(f"Created schedule {result['id']} for automation '{automation.get('name')}'")
        return result

    def get_schedule(self, schedule_id):
        with session_scope() as s:
            schedule = s.get(AutomationSchedule, schedule_id)
            return schedule.to_dict() if schedule else None

    def list_schedules(self, automation_id=None):
        with session_scope() as s:
            q = s.query(AutomationSchedule)
            if automation_id:
                q = q.filter(AutomationSchedule.automation_id == automation_id)
            return [sch.to_dict() for sch in q.all()]

    def update_schedule(self, schedule_id, updates):
        from devicekit.services.schedule_occurrences import interval_options
        updates = interval_options(updates)
        with session_scope() as s:
            schedule = s.get(AutomationSchedule, schedule_id)
            if not schedule:
                return None
            row = s.get(Automation, schedule.automation_id)
            if row and updates.get("enabled", schedule.enabled):
                workflow_screen.target(row.to_dict(), updates.get("device_id", schedule.device_id))
            if row and (row.template_source or {}).get("device") not in (
                    None, updates.get("device_id", schedule.device_id)):
                from devicekit.services.template_catalog import ReviewChanged
                raise ReviewChanged("Interval must use the phone bound to this copy.")
            if updates.get("enabled"):
                from devicekit.services.activation import bind_manual_trigger
                bind_manual_trigger(s.get(Automation, schedule.automation_id))
            for key in ("interval_minutes", "enabled", "device_id"):
                if key in updates:
                    setattr(schedule, key, updates[key])
            if "interval_minutes" in updates:
                schedule.next_run_at = time.time() + updates["interval_minutes"] * 60
            s.flush()
            result = schedule.to_dict()
        return result

    def delete_schedule(self, schedule_id):
        with session_scope() as s:
            schedule = s.get(AutomationSchedule, schedule_id)
            if not schedule:
                return False
            s.delete(schedule)
        logger.info(f"Deleted schedule {schedule_id}")
        return True

    def _job_schedule_tick(self, job):
        """Job handler for ``automation.schedule.tick`` — the unified replacement for the old
        per-mixin scheduler daemon. The always-on JobScheduler fires this every 30s; it
        enqueues an ``automation.run`` job for every due schedule and advances its clock."""
        return {"fired": self.run_due_automation_schedules()}

    def run_due_automation_schedules(self):
        """Enqueue a run for every enabled schedule whose ``next_run_at`` has passed, then
        advance its ``next_run_at``. Reads the DB each tick (short-lived session) so restarts
        and external edits are always reflected. Returns the number fired."""
        workflow_checkpoints.expire_waiting()
        now = time.time()
        with session_scope() as s:
            due = (
                s.query(AutomationSchedule)
                .filter(AutomationSchedule.enabled == True)  # noqa: E712
                .filter(AutomationSchedule.next_run_at <= now)
                .all()
            )
            due_specs = [(sch.id, sch.automation_id, sch.device_id, sch.next_run_at) for sch in due]
        fired = 0
        from devicekit.services.activation import active, revision_hash
        from devicekit.services.schedule_occurrences import ScheduleOccurrence
        for sched_id, automation_id, device_id, planned_at in due_specs:
            try:
                revision = active(automation_id)
                if not revision:
                    continue
                occurrence = ScheduleOccurrence(revision_hash(revision), planned_at, sched_id, device_id)
                run = self.execute_automation(automation_id, device_id, trigger_type="interval",
                                              snapshot=revision, occurrence=occurrence)
                if run:
                    fired += 1
                    logger.info(f"Scheduler enqueued automation {automation_id}")
            except Exception as e:
                logger.error(f"Scheduler error for {sched_id}: {e}")
        return fired

    def reconcile_interrupted_runs(self, reason="Backend restarted during run"):
        """Preserve fresh unclaimed runs and flag other interruptions for review."""
        now = time.time()
        with session_scope() as s:
            rows = (
                s.query(AutomationRun)
                .filter(AutomationRun.status.in_(("queued", "running")))
                .all()
            )
            n = 0
            for r in rows:
                if JobService.recoverable(s, r.id):
                    continue
                r.status = "failed"
                r.trigger = {**(r.trigger or {}), "needs_review": True}
                r.review_state = "open"
                r.error = reason + ". Outcome unconfirmed. Review before retrying."
                r.finished_at = now
                n += 1
            return n

    # ---------------------------------------------------------------
    # Clone / Export / Import
    # ---------------------------------------------------------------
    def clone_automation(self, automation_id, new_name=None):
        from devicekit.services.app_accounts import portable_role
        automation = self.get_automation(automation_id)
        if not automation:
            raise ValueError(f"Automation {automation_id} not found")
        steps = copy.deepcopy(automation.get("steps", []))
        for step in steps:
            step["id"] = str(uuid.uuid4())
        cloned = self.create_automation(
            name=new_name or f"{automation['name']} (Copy)",
            description=automation.get("description", ""),
            steps=steps,
            tags=list(automation.get("tags", [])),
            graph=copy.deepcopy(automation.get("graph")),
            template_source=copy.deepcopy(automation.get("template_source")),
            account_role=portable_role(automation),
            workspace_id=automation.get("workspace_id"),
        )
        logger.info(f"Cloned automation '{automation['name']}' -> '{cloned['name']}'")
        return cloned

    def export_automation(self, automation_id):
        from devicekit.services.app_accounts import portable_role
        automation = self.get_automation(automation_id)
        if not automation:
            raise ValueError(f"Automation {automation_id} not found")
        if automation.get("template_source"):
            raise ValueError("Use Phone tasks to export the private template without local bindings.")
        exported = copy.deepcopy(automation)
        role = portable_role(automation)
        if role:
            exported["account_role"] = role
        # webhook_token is credential-like (the token *is* the auth) — never export it.
        for key in ("id", "created_at", "updated_at", "webhook_token", "template_source", "phone_assignment",
                    "execution_limits", "workspace_id"):
            exported.pop(key, None)
        if exported.get("graph") is None:
            exported.pop("graph", None)
        for step in exported.get("steps", []):
            step.pop("id", None)
        return exported

    def import_automation(self, data, workspace_id=None):
        from devicekit.services.template_catalog import validate_manual_graph
        validate_manual_graph(data.get("graph"))
        name = data.get("name", "Imported Automation")
        return self.create_automation(
            name=name,
            description=data.get("description", ""),
            steps=data.get("steps", []),
            tags=data.get("tags", []),
            graph=data.get("graph"),
            account_role=data.get("account_role"),
            workspace_id=workspace_id,
        )
