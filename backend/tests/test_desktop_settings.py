"""Desktop host settings and background device polling. No real phone or ADB required."""
import subprocess
import sys
from unittest.mock import patch

import pytest

from devicekit.mixins.adb import AdbMixin
from devicekit.mixins.agent_device import AgentDeviceMixin
from devicekit.mixins.settings import SettingsMixin


def test_background_device_commands_have_no_windows_console():
    client = AdbMixin()
    with patch("devicekit.mixins.adb.subprocess.run") as run:
        run.return_value.stdout = "List of devices attached\nexample\tdevice\n"
        assert client.get_connected_devices() == ["example"]
        run.return_value.stdout = "Physical size: 1080x1920"
        client.swipe_up("example")
        run.return_value.stdout = "Success"
        assert client.install_apk("example.apk", "example") == (True, "Success")
    assert len(run.call_args_list) == 4
    for call in run.call_args_list:
        assert call.kwargs["creationflags"] == getattr(subprocess, "CREATE_NO_WINDOW", 0)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows console check")
def test_real_windows_child_has_no_visible_console():
    # Run a tiny stand-in through the actual ADB launch path, with no phone access.
    probe = (
        "import ctypes; from ctypes import wintypes; "
        "window = ctypes.windll.kernel32.GetConsoleWindow; window.restype = wintypes.HWND; "
        "visible = ctypes.windll.user32.IsWindowVisible; visible.argtypes = [wintypes.HWND]; "
        "print(visible(window()))"
    )
    with patch("devicekit.mixins.adb.ADB_PATH", sys.executable):
        assert AdbMixin().run_adb_command(["-I", "-c", probe]) == "0"


@pytest.mark.parametrize(("key", "value"), [
    ("general.default_device_timeout", 301),
    ("streaming.default_quality", ""),
    ("streaming.default_fps", True),
    ("streaming.recording_retention_days", 0),
    ("bundles.retention_days", 3.5),
    ("bundles.share_token_lifetime_minutes", 1),
])
def test_invalid_numbers_do_not_partially_save(fresh_db, key, value):
    client = SettingsMixin()
    with pytest.raises(ValueError):
        client.update_settings({"general.instance_name": "New name", key: value})
    assert client.get_setting("general.instance_name") == "DeviceKit"


def test_saved_agent_timeout_overrides_fallback_only(fresh_db):
    class Client(SettingsMixin, AgentDeviceMixin):
        pass

    client = Client()
    client.init_agent_registry()
    client.set_setting("general.default_device_timeout", 600)
    assert 0 < client.default_device_timeout() <= 300
    client.update_settings({"general.default_device_timeout": 42})
    assert client.default_device_timeout() == 42
    with patch.object(client, "default_device_timeout", wraps=client.default_device_timeout) as read:
        client.send_device_command("offline", "test")
        client.send_device_command("offline", "test", timeout=7)
        read.assert_called_once_with()

