"""Attach a private ADB server only to one explicitly selected Android emulator."""
from contextlib import contextmanager
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
from xml.etree import ElementTree


PACKAGE = "org.devicekit.samplechannel"


class ChannelFixture:
    def __init__(self, bridge, serial):
        self.bridge, self.serial = bridge, serial

    def shell(self, *args):
        return self.bridge("-s", self.serial, "shell", *args)

    def reset(self, case):
        assert case in ("empty","existing","wrong","switched")
        started = self.shell("am","start","-S","-W","-n", PACKAGE+"/.ChannelActivity", "--es","fixture_case",case)
        assert "Status: ok" in started, "The disposable Android fixture did not finish launching."

    def reconnect(self):
        def generation():
            entry, = self.bridge("devices","-l").splitlines()[1:]
            assert entry.split()[0:2] == [self.serial,"device"]
            return re.search(r"\btransport_id:(\d+)\b",entry)[1]
        before = generation()
        self.bridge("disconnect",self.serial)
        assert self.bridge("devices") == "List of devices attached"
        assert "connected" in self.bridge("connect",self.serial)
        assert self.shell("getprop","ro.kernel.qemu") == "1"
        after = generation()
        assert after != before
        return [before,after]

    def evidence(self):
        xml = self.shell("run-as",PACKAGE,"cat","shared_prefs/preview.xml")
        fields = {entry.get("name"):entry for entry in ElementTree.fromstring(xml)}
        return {key:int(fields[key].get("value")) for key in ("typed","cleared","submitted")} | {
            "empty":not fields["draft"].text,
            "existing_preserved":fields["draft"].text == "Existing fixture draft"}


@contextmanager
def connected(serial, apk):
    if not re.fullmatch(r"emulator-\d+",serial) or not apk.is_file():
        raise ValueError("Choose the owned sample-channel APK and its disposable emulator.")
    adb = shutil.which("adb")
    if not adb:
        raise ValueError("The test runner needs Android Platform-Tools.")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        port = str(sock.getsockname()[1])
    original = os.environ.get("ANDROID_ADB_SERVER_PORT")
    env = {**os.environ,"ANDROID_ADB_SERVER_PORT":port,"ADB_LOCAL_TRANSPORT_MAX_PORT":"5549"}
    alias = "127.0.0.1:"+str(int(serial.split("-")[1])+1)
    def bridge(*args):
        return subprocess.check_output([adb,"-P",port,*args],env=env,text=True,timeout=60).strip()
    bridge("--one-device","devicekit-test-no-usb","start-server")
    try:
        assert bridge("devices") == "List of devices attached"
        assert "connected" in bridge("connect",alias)
        fixture = ChannelFixture(bridge,alias)
        assert fixture.shell("getprop","ro.kernel.qemu") == "1"
        assert bridge("devices").splitlines()[1:] == [alias+"\tdevice"]
        assert "Success" in bridge("-s",alias,"install","-r",str(apk.resolve()))
        fixture.shell("input","keyevent","KEYCODE_WAKEUP")
        fixture.shell("wm","dismiss-keyguard")
        os.environ["ANDROID_ADB_SERVER_PORT"] = port
        yield fixture
    finally:
        if original is None:
            os.environ.pop("ANDROID_ADB_SERVER_PORT",None)
        else:
            os.environ["ANDROID_ADB_SERVER_PORT"] = original
        bridge("kill-server")
