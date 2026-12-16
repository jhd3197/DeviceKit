"""Verified, profile-aware state actions for the owned DeviceKit Reader sample."""
from dataclasses import dataclass, replace
import time
import uuid
import xml.etree.ElementTree as ET
from devicekit.services.run_outcomes import BlockRun

from devicekit.models.automation import LibraryItem
from devicekit.services.screen_actions import READER, RESOURCE, app_version_code
from devicekit.services import action_trials
from devicekit.services.workflow_screen import reader_guard
from devicekit_sdk.state_action import LayoutChanged, Observation, StateAction

ITEMS = ("field-notes", "reading-list")
ACTIVITY = READER + "/.ReaderActivity"
PREFIX = READER + ":id/"
DEFAULT_BUTTON = PREFIX + "save_item"


@dataclass(frozen=True)
class ReaderTask:
    action: StateAction
    marker: str
    description: str
    button: str
    count: str
    preview: str


SAVE = ReaderTask(StateAction("reader_ensure_saved", "Save Reader item", READER, "unsaved", "saved"),
                  "saved", "Save ", DEFAULT_BUTTON, "save_taps", "would_save")
READ = ReaderTask(StateAction("reader_mark_read", "Mark Reader item as read", READER, "unread", "read", (4, 6)),
                  "read", "Mark as read ", PREFIX + "mark_read", "mark_taps", "would_mark_read")
SAVE_TYPES = ("reader_ensure_saved", "reader_check_saved")
READ_TYPES = ("reader_mark_read", "reader_check_read")
CHECKS = {"saved": replace(SAVE.action, action="reader_check_saved", name="Check saved Reader item"),
          "read": replace(READ.action, action="reader_check_read", name="Check read Reader item")}


class ReaderLayoutChanged(LayoutChanged):
    reason = "Reader controls changed"

def steps(doc, kinds=SAVE_TYPES + READ_TYPES):
    sequence = (doc.get("graph") or {}).get("nodes", doc.get("steps") or [])
    return [step for step in sequence
            if step.get("type", "").removeprefix("dk.") in kinds]


def policy_key(workspace):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "devicekit:reader/save/" +
                          ("global" if workspace is None else "workspace/" + workspace)))


def policy(session, workspace):
    row = session.get(LibraryItem, policy_key(workspace))
    if row is None:
        return None, 1, [DEFAULT_BUTTON]
    return row, row.selected, row.history[row.selected - 1]["buttons"]


def _read_screen(phone):
    if phone.app_current().get("package") != READER:
        return None
    xml = phone.dump_hierarchy()
    if len(xml) > 2_000_000 or "<!" in xml:
        raise ValueError("Invalid Reader screen.")
    nodes = [node for node in ET.fromstring(xml).iter("node")
             if node.get("package") == READER and node.get("visible-to-user") != "false"]
    keys = [node.get("text") for node in nodes if node.get("resource-id") == PREFIX + "item_key"]
    if len(keys) != 1 or keys[0] not in ITEMS or phone.app_current().get("package") != READER:
        return None
    return keys[0], nodes


def _button(screen, accepted, task=SAVE):
    """Return the unique item-specific control, or None for the confirmed target state."""
    item, nodes = screen
    description = task.description + item
    markers = [n for n in nodes if n.get("resource-id") == PREFIX + task.marker]
    candidates = [n for n in nodes if n.get("content-desc") == description
                  or n.get("resource-id") in accepted]
    if len(markers) == 1 and not candidates:
        return None
    if len(candidates) == 1 and not markers:
        node = candidates[0]
        key = node.get("resource-id", "")
        if (RESOURCE.fullmatch(key) and key.startswith(PREFIX)
                and sum(n.get("resource-id") == key for n in nodes) == 1
                and node.get("content-desc") == description
                and node.get("enabled") == "true" and node.get("clickable") == "true"):
            return key
    raise ReaderLayoutChanged("Reader shows conflicting or unfamiliar controls for this item.")


def repair_candidate(client, device, accepted):
    if not isinstance(device, str) or not device.strip():
        raise ValueError("Select the phone showing Reader.")
    screen = _read_screen(client.get_device(device))
    if not screen:
        raise ValueError("Open an unsaved Reader item on this phone.")
    button = _button(screen, accepted)
    if not button:
        raise ValueError("Open an unsaved item to inspect its save button.")
    if button in accepted:
        raise ValueError("The shared action already recognizes this button.")
    return screen[0], button


def _wait_for_button(phone, item, accepted, require_saved=False, task=SAVE):
    deadline = time.monotonic() + 5
    while True:
        screen = _read_screen(phone)
        if screen and screen[0] == item:
            button = _button(screen, accepted, task)
            if button and button not in accepted:
                if task == SAVE:
                    raise ReaderLayoutChanged("Reader save button changed. Use Phone tasks → Repair Reader action.")
                raise ReaderLayoutChanged("Reader's mark-as-read button changed. Review the installed driver.")
            if not require_saved or button is None:
                return button
        if time.monotonic() >= deadline:
            raise ValueError(f"Could not verify the {task.action.target if require_saved else 'item'} state for {item}.")
        time.sleep(0.2)


def ensure_saved(client, config, device_id):
    return _visit_item(client, config, device_id, rehearse=False)


def rehearse_save(client, config, device_id):
    return _visit_item(client, config, device_id, rehearse=True)


def check_saved(client, config, device_id):
    return _visit_item(client, config, device_id, rehearse=True, check=True)


def mark_read(client, config, device_id):
    return _visit_item(client, config, device_id, rehearse=False, task=READ)


def rehearse_read(client, config, device_id):
    return _visit_item(client, config, device_id, rehearse=True, task=READ)


def check_read(client, config, device_id):
    return _visit_item(client, config, device_id, rehearse=True, task=READ, check=True)


def _visit_item(client, config, device_id, *, rehearse, task=SAVE, check=False):
    item = config.get("item_id")
    if item not in ITEMS:
        raise ValueError("Choose a Reader item: " + ", ".join(ITEMS))
    if not device_id:
        raise ValueError("Select an Android phone with DeviceKit Reader installed.")
    lock = client.acquire_device_lock(device_id, task.action.name, timeout=90)
    if not lock:
        raise ValueError("The selected phone is busy.")
    try:
        adapter = {"buttons": [task.button], "revision": 1}
        if task == SAVE:
            adapter = action_trials.selected(config.get("_reader", adapter), device_id)
        return _verify_item(client, device_id, item, adapter, rehearse, task, check)
    finally:
        client.release_device_lock(device_id, lock_id=lock["lock_id"])


def _verify_item(client, device_id, item, adapter, rehearse, task, check):
    phone = client.get_device(device_id)
    version_code = app_version_code(phone, READER)
    def open_item():
        args = ["am", "start", "-W", "-n", ACTIVITY, "--es", "item_id", item, *reader_guard(device_id)]
        launch = phone.shell(args, timeout=15)
        if launch.exit_code or "Status: ok" not in launch.output:
            raise ValueError("Could not open the item. Check that DeviceKit Reader is installed.")

    def inspect(confirming):
        control = _wait_for_button(phone, item, adapter["buttons"], confirming, task)
        return Observation(task.action.initial if control else task.action.target, control)

    def apply(observed):
        phone(packageName=READER, resourceId=observed.control, description=task.description + item,
              clickable=True, enabled=True).click(timeout=2)

    action = CHECKS[task.marker] if check else task.action
    missing = (f"reader_item_{action.initial}",f"Reader shows the selected item as {action.initial}.") if check else None
    state = action.run(device_id, item, adapter["revision"], version_code, open_item=open_item,
                       inspect=inspect, apply=apply, rehearsal=rehearse, missing_outcome=missing)
    result = {"item_id": item, "before": state["before"], "after": state["after"],
              task.count: state["changes"], "action_revision": adapter["revision"]}
    if rehearse:
        result[task.preview] = state["would_change"]
    if version_code is not None:
        result["app_version_code"] = version_code
    return result
