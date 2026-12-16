"""Pairing errors reach the installer without disclosing headers, enrollment keys or codes."""
from io import BytesIO
import json
import os
from pathlib import Path
import tempfile
from unittest.mock import patch
from urllib.error import HTTPError
import unittest
import uuid

from usb_pair import PairSession, adb_executable, pairing_activity_open


class PairingErrors(unittest.TestCase):
    def test_android_draw_timeout_requires_the_resumed_pairing_activity(self):
        def activities(*args):
            self.assertEqual(args, ("shell", "dumpsys", "activity", "activities"))
            return self.activities
        self.activities = "topResumedActivity=ActivityRecord{aabb u0 com.devicekit.agent/.UsbPairActivity t17}"
        self.assertTrue(pairing_activity_open(activities, "Status: timeout"))
        self.activities = ("Hist #0: ActivityRecord{aabb u0 com.devicekit.agent/.UsbPairActivity t17}\n"
                           "mResumedActivity: ActivityRecord{bbbb u0 org.devicekit.reader/.ReaderActivity t18}")
        self.assertFalse(pairing_activity_open(activities, "Status: timeout"))
        self.activities = "topResumedActivity=ActivityRecord{aabb u0 com.devicekit.agent/.UsbPairActivityExtra t17}"
        self.assertFalse(pairing_activity_open(activities, "Status: timeout"))
        self.assertFalse(pairing_activity_open(activities, "Error: Activity class does not exist."))

    def test_pairing_falls_back_to_installed_wheel(self):
        with tempfile.TemporaryDirectory() as tmp, patch("usb_pair.shutil.which",return_value=None), patch.dict(os.environ,{},clear=True):
            binary = Path(tmp) / "adb.exe"
            binary.touch()
            self.assertEqual(adb_executable(binary),str(binary))
            with self.assertRaises(ValueError):
                adb_executable(Path("adb.exe"))

    def test_pairing_finds_platform_tools_in_the_configured_sdk(self):
        with tempfile.TemporaryDirectory() as tmp:
            binary = Path(tmp)/"platform-tools"/("adb.exe" if os.name == "nt" else "adb")
            binary.parent.mkdir()
            binary.touch()
            with patch("usb_pair.shutil.which",return_value=None), patch.dict(os.environ,{"ANDROID_HOME":tmp}):
                self.assertEqual(Path(adb_executable()),binary)

    def test_clock_rejection_returns_actionable_terminal_error(self):
        def denied(*args):
            raise HTTPError("http://localhost",401,"Unauthorized",{},BytesIO(json.dumps(
                {"error":"timestamp outside window"}).encode()))
        session = PairSession(7320,"test-phone",denied)
        path = "/"+session.token+"/agent-device/register"
        headers = {key:"private-test-header" for key in ("X-Agent-Signature","X-Agent-Timestamp","X-Agent-Nonce")}
        with self.assertRaises(HTTPError):
            session.dispatch("POST",path,{"installation_id":str(uuid.uuid4())},headers)
        self.assertTrue(session.complete.is_set() and session.prompt.is_set())
        self.assertIn("clocks differ",session.failure)
        self.assertNotIn("private-test-header",session.failure)
        self.assertFalse(session.registered)


if __name__ == "__main__":
    unittest.main()
