"""devicekit-whatsapp: the channel is found in WhatsApp's Updates tab or in its Chats tab.

WhatsApp announced that Channels move from Updates to Chats around 2026-12-20. These run the whole
``post_channel`` adapter against a fake phone whose two tabs hold what each test puts there. The
adapter is loaded from its source file, so nothing is installed into ``devicekit/extensions/``.
"""
import importlib.util
from pathlib import Path
from types import SimpleNamespace
from xml.etree.ElementTree import Element, SubElement, tostring

import pytest

from devicekit_sdk.appdriver import AppDriverError

PKG = "com.whatsapp.w4b"
NAME = "Tunotica"
TEXT = "*El día en Tunotica*\n\n▪ Una noticia.\nhttps://tunotica.com/"
SOURCE = Path(__file__).resolve().parents[2] / "builtin-extensions/devicekit-whatsapp/backend/adapters.py"

# What a tab can list: (resource id of the name, the name, what a tap opens).
CHANNEL = ("conversations_row_contact_name", NAME, "channel")
SAME_NAME_CHAT = ("conversations_row_contact_name", NAME, "chat")
STATUS = ("contact_name", NAME, "status")       # the channel's own status, at the top of Updates
OTHERS = [("conversations_row_contact_name", "Ana", "chat"),
          ("conversations_row_contact_name", NAME + " Deportes", "channel")]


def _adapters():
    spec = importlib.util.spec_from_file_location("whatsapp_adapters_source", SOURCE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _Phone:
    def __init__(self, tabs):
        self.tabs = tabs                        # tab name -> its rows
        self.screen, self.title = "launcher", ""
        self.composer = ""
        self.tapped, self.opened, self.typed, self.sent = [], [], [], []

    def nodes(self):
        """(resource id, text, description, what a tap does) for everything on screen."""
        if self.screen in ("launcher", "status"):
            return []
        if self.screen in ("channel", "chat"):
            found = [("conversation_contact_name", self.title, "", None), ("entry", self.composer, "", None)]
            if self.screen == "channel":
                found.append(("newsletter_icon", "", "", None))
            return found + ([("send", "", "Send", self.send)] if self.composer else [])
        bar = [("bottom_nav", "", "", None)]
        bar += [("", "", tab, lambda tab=tab: self.show(tab)) for tab in self.tabs]
        return bar + [(rid, text, "", lambda text=text, kind=kind: self.open(kind, text))
                      for rid, text, kind in self.tabs.get(self.screen, [])]

    def show(self, tab):
        self.screen = tab
        self.tapped.append(tab)

    def open(self, kind, title):
        self.screen, self.title = kind, title
        self.opened.append((kind, title))

    def send(self):
        self.sent.append((self.screen, self.title, self.composer))
        self.composer = ""

    # ---- the uiautomator2 device
    def __call__(self, resourceId=None, text=None, description=None):
        return _El(self, resourceId, text, description)

    def app_current(self):
        return {"package": "launcher" if self.screen == "launcher" else PKG, "activity": self.screen}

    def dump_hierarchy(self):
        root = Element("hierarchy")
        for rid, text, description, _ in self.nodes():
            SubElement(root, "node", {"resource-id": f"{PKG}:id/{rid}" if rid else "", "text": text,
                                      "content-desc": description, "package": PKG, "visible-to-user": "true"})
        return tostring(root, encoding="unicode")

    # ---- the driver's control seam
    def press(self, key):
        self.screen = "launcher"

    def shell(self, command):
        if command.startswith("am start"):
            self.screen = next(iter(self.tabs))
        return ""


class _El:
    def __init__(self, phone, rid, text, description):
        self.phone, self.wanted = phone, (rid, text, description)

    def found(self):
        rid, text, description = self.wanted
        return [n for n in self.phone.nodes()
                if (rid is None or f"{PKG}:id/{n[0]}" == rid) and (text is None or n[1] == text)
                and (description is None or n[2] == description)]

    def exists(self, timeout=0):
        return bool(self.found())

    @property
    def count(self):
        return len(self.found())

    def click(self):
        self.found()[0][3]()

    def get_text(self):
        return self.found()[0][1]

    def set_text(self, value):
        self.phone.composer = value
        self.phone.typed.append(value)

    def clear_text(self):
        self.phone.composer = ""


def _post(tabs, dry_run=True):
    """Run the adapter as the driver does -> (the phone, the error or None)."""
    adapters, phone = _adapters(), _Phone(tabs)
    ctx = SimpleNamespace(
        device_id="phone", version="2.26.48.77", package=PKG, control=phone, shell=phone.shell,
        sleep=lambda seconds: None, _host=SimpleNamespace(get_device=lambda device: phone),
        vars={"channel": NAME, "text": TEXT, "dry_run": dry_run})
    adapter, = adapters.ADAPTERS["post_channel"]
    try:
        for step in adapter.steps:
            step(ctx)
    except AppDriverError as error:
        return phone, error
    return phone, None


@pytest.mark.parametrize("tabs, looked_in", [
    ({"Chats": OTHERS, "Updates": [STATUS, CHANNEL]}, ["Updates"]),
    ({"Chats": [*OTHERS, CHANNEL], "Updates": [STATUS]}, ["Updates", "Chats"]),
    ({"Chats": [*OTHERS, CHANNEL], "Updates": [STATUS, CHANNEL]}, ["Updates"]),
    ({"Chats": [*OTHERS, CHANNEL], "Calls": []}, ["Chats"]),
    ({"Chats": [*OTHERS, CHANNEL], "Novedades": [STATUS]}, ["Novedades", "Chats"]),
], ids=["updates_only", "chats_only", "both", "no_updates_tab", "chats_only_in_spanish"])
def test_channel_is_found_in_either_tab(tabs, looked_in):
    phone, error = _post(tabs)
    assert error is None
    assert phone.tapped == looked_in and phone.opened == [("channel", NAME)]
    assert phone.typed == [TEXT] and phone.composer == "" and phone.sent == []

    phone, error = _post(tabs, dry_run=False)
    assert error is None and phone.sent == [("channel", NAME, TEXT)]


@pytest.mark.parametrize("tabs, message", [
    ({"Chats": OTHERS, "Updates": [STATUS]}, "not in the Updates or Chats tab"),
    ({"Calls": [], "Tools": []}, "could not find the Updates or Chats tab"),
    ({"Chats": OTHERS, "Updates": [CHANNEL, CHANNEL]}, "Several channel rows"),
    ({"Chats": [SAME_NAME_CHAT, CHANNEL], "Updates": [STATUS]}, "Several channel rows"),
], ids=["neither", "no_tabs", "two_in_updates", "a_chat_and_the_channel"])
def test_channel_is_not_guessed(tabs, message):
    phone, error = _post(tabs, dry_run=False)
    assert message in str(error)
    assert phone.opened == [] and phone.typed == [] and phone.sent == []


def test_chat_with_the_channels_name_is_never_written_to():
    phone, error = _post({"Chats": [*OTHERS, SAME_NAME_CHAT], "Updates": [STATUS]}, dry_run=False)
    assert "Could not confirm the selected channel" in str(error)
    assert phone.opened == [("chat", NAME)] and phone.typed == [] and phone.sent == []
