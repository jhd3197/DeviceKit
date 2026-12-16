"""Everything the cleaner asks of a phone, over adb.

Reads go straight to ``run_adb_command`` and not through ``device_control(...).shell``: that one
reserves the phone's screen, and a scan must never make a scheduled post wait for a screen it does
not use. The three changes (uninstall, switch off, switch on) do go through ``device_control``, so
none of them happens in the middle of someone else's flow.

Each read comes back base64-encoded with an end marker. Encoded, because the host decodes adb
output with the PC's own code page and one app name with an accent could lose the whole answer.
Marked, because the host returns an empty string both for "no output" and for "the phone did not
answer", and the cleaner must never take the second for "the app is gone".
"""
import base64
import binascii

import devicekit_sdk
from devicekit_sdk import require_permission

SLUG = "devicekit-cleaner"
END = "__dk_end__"


class PhoneError(RuntimeError):
    """The phone is not connected, or stopped answering."""


# The filters run on the phone: the full dumps are over 3 MB, what is left is about 200 KB.
PACKAGES = ("dumpsys package packages | grep -E '^Hidden system packages|^  Package \\[|"
            "^    (codePath|flags|versionName|installerPackageName|firstInstallTime)=|"
            "^    User [0-9]+:|^      firstInstallTime='")
# The first lines hold the oldest event, which tells how far back the event log goes. A last use in
# the 1970s is how the phone says "never".
USAGE = ("dumpsys usagestats | sed -nE -e 1,8p -e '/^ +[0-9]{12,}=/p' "
         "-e '/type=ACTIVITY_RESUMED/s/ class=.*//p' "
         "-e '/lastTime(Used)?=.19[67]/d' -e '/lastTime(Used)?=/s/ totalTimeVisible.*//p'")
# The name its owner gave the phone, then the model number.
MODEL = "settings get global device_name; getprop ro.product.model"
SIZES = "dumpsys diskstats | grep -E '^(Package Names|App Sizes|App Data Sizes): '"
# One call for the short answers. Every section starts with "@@name".
DETAILS = "; ".join((
    "echo @@clock", "date +%s", "date +%z",
    "echo @@model", MODEL,
    "echo @@space", "df -k /data",
    "echo @@icons", "cmd package query-activities --brief -a android.intent.action.MAIN "
                    "-c android.intent.category.LAUNCHER",
    "echo @@home", "cmd package resolve-activity --brief -a android.intent.action.MAIN "
                   "-c android.intent.category.HOME",
    "echo @@keyboard", "settings get secure default_input_method",
    "echo @@roles", "dumpsys role | grep -E 'name=|holders='",
    "echo @@accessibility", "settings get secure enabled_accessibility_services",
    "echo @@notifications", "settings get secure enabled_notification_listeners",
    "echo @@admins", "dumpsys device_policy | grep -E '^  [A-Za-z]|^    [A-Za-z0-9_.]+/|admin=ComponentInfo'",
))


def names(launcher):
    """The home screen app keeps the name of every app that has an icon."""
    return f"dumpsys activity {launcher} | grep title= | grep ComponentInfo"


def folder_sizes(paths):
    return f"du -sk {' '.join(paths)}"


def one_package(package):
    return f"dumpsys package {package} | grep -E '^Hidden system packages|^  Package \\[|^    flags=|^    User [0-9]+:'"


FREE_SPACE = "df -k /data"


def _host():
    require_permission(SLUG, "adb")
    host = devicekit_sdk.get_host()
    if host is None:
        raise PhoneError("DeviceKit is still starting.")
    return host


def connected():
    """Serials of the phones adb can reach right now."""
    return list(_host().get_connected_devices())


def read(device_id, command):
    """Run one read-only command and return its output, or raise :class:`PhoneError`."""
    raw = _host().run_adb_command(
        ["shell", f"({command}; echo; echo {END}) 2>/dev/null | base64"], device=device_id)
    try:
        text = base64.b64decode("".join((raw or "").split())).decode("utf-8", "replace")
    except (binascii.Error, ValueError):
        text = ""
    body, marker, _ = text.rpartition(END)
    if not marker:
        raise PhoneError("The phone stopped answering. Check the cable and try again.")
    return body.replace("\r\n", "\n")


def uninstall(device_id, package):
    return str(devicekit_sdk.device_control(SLUG, device_id).uninstall_app(package) or "").strip()


def switch_off(device_id, package):
    return str(devicekit_sdk.device_control(SLUG, device_id).shell(
        f"pm disable-user --user 0 {package}") or "").strip()


def switch_on(device_id, package):
    return str(devicekit_sdk.device_control(SLUG, device_id).shell(
        f"pm enable --user 0 {package}") or "").strip()
