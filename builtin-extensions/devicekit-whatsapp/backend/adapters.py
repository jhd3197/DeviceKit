"""Version-keyed UI adapters for WhatsApp Business (``com.whatsapp.w4b``).

Two flows, each an ordered list of steps (``step(ctx) -> str``, raising to fail loud):

- ``send_direct``: open the recipient's chat with the text already in the composer, then send.
- ``post_channel``: open a Channel the account administers, type the text, then send.

Selectors are resource ids (``<package>:id/entry``, ``<package>:id/send``), so they do not depend on
the phone's language. Everything up to the Send tap is safe to retry; after the tap ``ctx.vars
['tapped']`` is set, and a failure from then on raises :class:`SendUnverified`, which the daily job
never retries (the message may already be out).

The ``2.25-2.26`` adapters were checked with dry runs on 2.26.48.77 on a Galaxy A13 (Android 13,
English UI) on 2026-12-12: chat links, a number not on WhatsApp, the Channel, the daily job against
the real feed. A WhatsApp update that moves these screens gets a new adapter; until then the
version ceiling keeps the driver from tapping a build nobody checked.
"""
import re
import xml.etree.ElementTree as ET
import time
from urllib.parse import quote

from devicekit_sdk.appdriver import AppDriverError, VersionAdapter
from devicekit_sdk import verified_effect

# Text that means the screen is not a chat we can send from, matched case-insensitively against
# what is on screen. English and Spanish, the two languages the phone is likely to run.
NOT_ON_WHATSAPP = ("isn't on whatsapp", "is not on whatsapp", "no está en whatsapp", "no esta en whatsapp")
OUTDATED = ("version of whatsapp", "outdated", "expired", "desactualizad", "caducad", "venció")
REGISTRATION_ACTIVITIES = ("registration", "eula", "verifynumber", "registername")

ENTRY_TIMEOUT = 15.0
CONFIRM_TIMEOUT = 10.0


class SendUnverified(AppDriverError):
    """Send was tapped but the driver could not confirm the message left. Never retried
    automatically: a retry could deliver the same message twice."""


class NotSetUp(AppDriverError):
    """WhatsApp is installed but not registered on this phone (terms or number screen)."""


def norm(text):
    """Text compared as the composer shows it: markup and whitespace dropped, lower case."""
    return re.sub(r"[\s*_~`]", "", str(text or "")).lower()


class UI:
    """Small wrapper over the host's uiautomator2 device, keyed by resource-id names."""

    def __init__(self, ctx):
        self.ctx = ctx
        self.d = ctx._host.get_device(ctx.device_id)
        self.pkg = ctx.package

    def rid(self, name):
        return f"{self.pkg}:id/{name}"

    def el(self, name):
        return self.d(resourceId=self.rid(name))

    def exists(self, name, timeout=0.0):
        try:
            return bool(self.el(name).exists(timeout=timeout))
        except Exception:
            return False

    def text(self, name):
        try:
            el = self.el(name)
            return (el.get_text() or "") if el.exists(timeout=0) else ""
        except Exception:
            return ""

    def screen_has(self, needles):
        """The first needle found anywhere on screen (case-insensitive), else ''."""
        try:
            xml = self.d.dump_hierarchy() or ""
        except Exception:
            return ""
        low = xml.lower()
        for n in needles:
            if n.lower() in low:
                return n
        return ""

    def current(self):
        try:
            return self.d.app_current() or {}
        except Exception:
            return {}


# --------------------------------------------------------------------------- shared steps
def prepare_device(ctx):
    """Wake the screen and make sure no lock screen is up: the taps cannot pass a PIN."""
    ctx.shell("input keyevent KEYCODE_WAKEUP")
    if "isKeyguardShowing=true" in (ctx.shell("dumpsys window") or ""):
        ctx.shell("wm dismiss-keyguard")
        ctx.sleep(1)
        if "isKeyguardShowing=true" in (ctx.shell("dumpsys window") or ""):
            raise AppDriverError("the phone is locked: remove the screen lock or unlock it first")
    return "screen awake, no lock screen"


def guard_screen(ctx):
    """Refuse anything but a chat composer: not registered, an outdated build, a number that is
    not on WhatsApp. Waits up to ENTRY_TIMEOUT for the composer."""
    ui = UI(ctx)
    deadline = time.time() + ENTRY_TIMEOUT
    while True:
        cur = ui.current()
        activity = str(cur.get("activity") or "").lower()
        if cur.get("package") == ctx.package and any(a in activity for a in REGISTRATION_ACTIVITIES):
            raise NotSetUp(f"{ctx.package} is not set up on this phone (on {cur.get('activity')})")
        if ui.exists("entry", timeout=1.0):
            return "chat composer open"
        hit = ui.screen_has(NOT_ON_WHATSAPP)
        if hit:
            raise AppDriverError("that phone number is not on WhatsApp")
        hit = ui.screen_has(OUTDATED)
        if hit:
            raise AppDriverError(f"WhatsApp shows an update/expiry screen ('{hit}'): update it, "
                                 "check the flow, then raise the version ceiling")
        if time.time() >= deadline:
            raise AppDriverError(f"no chat composer after {ENTRY_TIMEOUT:.0f}s "
                                 f"(on {cur.get('package')}/{cur.get('activity')})")


def check_prefilled(ctx):
    """The composer holds the whole message (whitespace and markup aside), so Send sends exactly
    what we meant. On the phone a 594-character post with emoji and line breaks arrived intact."""
    want = norm(ctx.vars["text"])
    got = norm(UI(ctx).text("entry"))
    if not want or got != want:
        detail = "it is empty" if not got else f"it holds {len(got)} of {len(want)} characters"
        if got and got != want[:len(got)]:
            detail = "it holds different text"
        raise AppDriverError(f"the composer does not hold the whole message ({detail}); nothing sent")
    return "message is in the composer"


def send_or_dry_run(ctx):
    """Tap Send, or in a dry run clear the composer and stop."""
    ui = UI(ctx)
    if ctx.vars.get("dry_run"):
        try:
            if "channel" in ctx.vars:
                verify_channel(ctx, ui)
            entry = ui.el("entry")
            if entry.get_text() != ctx.vars["text"]:
                raise AppDriverError("rehearsal text changed before clearing. Check the draft on the phone.")
            entry.clear_text()
            for _ in range(4):
                if "channel" in ctx.vars:
                    verify_channel(ctx, ui)
                if entry.exists(timeout=0) and composer_empty(ctx, ui, entry.get_text()):
                    break
                ctx.sleep(0.25)
            else:
                raise AppDriverError("could not verify an empty composer. Check the draft on the phone.")
        except AppDriverError:
            raise
        except Exception as exc:
            raise AppDriverError("could not verify an empty composer. Check the draft on the phone.") from exc
        return "dry run: message typed, then cleared (not sent)"
    if not ui.exists("send", timeout=3.0):
        raise AppDriverError("no Send button next to the composer; nothing sent")
    activity = ui.current().get("activity")
    if not activity or ui.current().get("package") != ctx.package:
        raise AppDriverError("could not confirm the foreground composer before Send")
    if "channel" in ctx.vars:
        verify_channel(ctx, ui)
    label = "channel composer" if "channel" in ctx.vars else "direct chat composer"
    if ctx.vars.get("before_send"):
        ctx.vars["before_send"](ctx.version)
    with verified_effect(ctx.device_id, "whatsapp_submit", label, ctx.version):
        ctx.vars["tapped"] = True
        try:
            ui.el("send").click()
            confirm_sent(ctx, activity)
        except Exception as exc:
            raise SendUnverified("Send was attempted. Check the conversation before retrying.") from exc
    return "tapped Send and observed the empty composer"


def confirm_sent(ctx, activity):
    """Only an explicit empty value from the same visible composer confirms submission."""
    ui = UI(ctx)
    deadline = time.time() + CONFIRM_TIMEOUT
    while time.time() < deadline:
        current = ui.current()
        if current.get("package") == ctx.package and current.get("activity") == activity:
            if "channel" in ctx.vars:
                verify_channel(ctx, ui)
            entry = ui.el("entry")
            if entry.exists(timeout=0) and composer_empty(ctx, ui, entry.get_text()):
                return
        ctx.sleep(0.5)
    raise SendUnverified("tapped Send but the text is still in the composer; check the chat by hand")


def leave(ctx):
    """Go back to the home screen so the next run starts clean."""
    try:
        ctx.control.press("home")
    except Exception:
        ctx.shell("input keyevent KEYCODE_HOME")
    return "back on the home screen"


# --------------------------------------------------------------------------- send_direct
# FLAG_ACTIVITY_NEW_TASK | FLAG_ACTIVITY_CLEAR_TASK. Without them, a WhatsApp task left in the
# background swallows every other link instead of coming to the front (seen on 2.26.48.77).
LINK_FLAGS = "0x10008000"
LAUNCH_WAIT = 8.0
HOME_WAIT = 3.0


def send_home(ctx, ui=None):
    """Put WhatsApp in the background. A dialog or picker an earlier run left in front (the
    "isn't on WhatsApp" box, say) makes the next chat link land on WhatsApp's home screen
    instead of the chat; seen every time on 2.26.48.77."""
    ui = ui or UI(ctx)
    if ui.current().get("package") != ctx.package:
        return
    leave(ctx)
    deadline = time.time() + HOME_WAIT
    while ui.current().get("package") == ctx.package and time.time() < deadline:
        ctx.sleep(0.3)


def link_landed(ctx, ui):
    """The link reached a screen guard_screen can judge: the composer, the "not on WhatsApp"
    message, an update screen or a registration screen."""
    cur = ui.current()
    if cur.get("package") != ctx.package:
        return False
    activity = str(cur.get("activity") or "").lower()
    if any(a in activity for a in REGISTRATION_ACTIVITIES):
        return True
    return ui.exists("entry") or bool(ui.screen_has(NOT_ON_WHATSAPP + OUTDATED))


def open_chat_link(ctx):
    """Open the recipient's chat with the text filled in. The link is percent-encoded (no spaces,
    quotes or '&' left bare) and aimed at the package so the other WhatsApp never answers it.
    WhatsApp goes to the background first; the link counts as opened only once it shows a screen
    guard_screen can judge, and is fired once more if it does not (nothing is typed before)."""
    url = (f"https://api.whatsapp.com/send?phone={ctx.vars['phone']}"
           f"&text={quote(ctx.vars['text'], safe='')}")
    command = f"am start -f {LINK_FLAGS} -a android.intent.action.VIEW -d '{url}' -p {ctx.package}"
    ui = UI(ctx)
    for attempt in (1, 2):
        send_home(ctx, ui)
        ctx.shell(command)
        deadline = time.time() + LAUNCH_WAIT
        while time.time() < deadline:
            if link_landed(ctx, ui):
                return "opened the chat link" + (" (second try)" if attempt == 2 else "")
            ctx.sleep(0.5)
    cur = ui.current()
    if cur.get("package") == ctx.package:
        return "opened the chat link (screen not recognised)"   # guard_screen names the problem
    raise AppDriverError(f"WhatsApp did not come to the front after opening the chat link twice "
                         f"(on {cur.get('package')})")


# --------------------------------------------------------------------------- post_channel
UPDATES_TAB = ("Updates", "Novedades")          # each tab carries its name as content-desc
CHATS_TAB = ("Chats",)                          # the same word in Spanish
HOME_TIMEOUT = 10.0


def launcher_activity(ctx):
    """WhatsApp's launcher component as the phone resolves it (``am start -p`` with the launcher
    category does not resolve on Android 13), else the one 2.26 ships."""
    out = ctx.shell(f"cmd package resolve-activity --brief -a android.intent.action.MAIN "
                    f"-c android.intent.category.LAUNCHER {ctx.package}") or ""
    for line in reversed(out.strip().splitlines()):
        line = line.strip()
        if line.startswith(ctx.package + "/"):
            return line
    return f"{ctx.package}/com.whatsapp.Main"


def open_home(ctx, ui):
    """Start WhatsApp on its home screen (the one with the tab bar). A plain launch resumes the
    last screen, usually the chat the last link opened, where the tab bar is hidden; a launch
    with a cleared task starts at home. Steps back at most three times if it still is not."""
    send_home(ctx, ui)
    ctx.shell(f"am start -f {LINK_FLAGS} -n {launcher_activity(ctx)}")
    deadline = time.time() + HOME_TIMEOUT
    while time.time() < deadline:
        if ui.exists("bottom_nav"):
            return True
        ctx.sleep(0.5)
    for _ in range(3):
        if ui.current().get("package") != ctx.package:
            return False
        ctx.control.press("back")
        ctx.sleep(1)
        if ui.exists("bottom_nav", timeout=1.0):
            return True
    return False


def open_tab(ui, labels):
    """Tap the home tab that carries one of these names; False when none is there."""
    for label, wait in zip(labels, (3.0, 0.5)):
        tab = ui.d(description=label)
        if tab.exists(timeout=wait):
            tab.click()
            return True
    return False


def find_channel(ui, name):
    """The channel's row by its exact name, in Updates or else in Chats: WhatsApp announced that
    Channels move there around 2026-12-20. Only a list row counts, because Updates also shows the
    name on the channel's status. A chat can carry the name too: two rows are refused here, and a
    lone chat by verify_channel once it is open, before anything is typed."""
    seen = False
    for labels in (UPDATES_TAB, CHATS_TAB):
        if not open_tab(ui, labels):
            continue
        seen = True
        row = ui.d(resourceId=ui.rid("conversations_row_contact_name"), text=name)
        if row.exists(timeout=5.0):
            if row.count != 1:
                raise AppDriverError("Several channel rows match. Check the channel on the phone.")
            return row
    if not seen:
        raise AppDriverError("could not find the Updates or Chats tab")
    raise AppDriverError(f"channel '{name}' is not in the Updates or Chats tab")


def open_channel(ctx):
    """Open WhatsApp's home screen, then the channel by its exact name, in Updates or Chats."""
    ui = UI(ctx)
    if not open_home(ctx, ui):
        cur = ui.current()
        raise AppDriverError(f"WhatsApp's home screen did not open "
                             f"(on {cur.get('package')}/{cur.get('activity')})")
    name = ctx.vars["channel"]
    find_channel(ui, name).click()
    ctx.sleep(1)
    return f"opened channel '{name}'"


def verify_channel(ctx, ui):
    """A visible, unambiguous channel header must agree with the reviewed destination."""
    try:
        current = ui.current()
        if current.get("package") != ctx.package or not current.get("activity"):
            raise ValueError()
        xml = ui.d.dump_hierarchy()
        if len(xml) > 2_000_000 or "<!" in xml:
            raise ValueError()
        root = ET.fromstring(xml)
        visible = [node for node in root.iter("node") if node.get("visible-to-user") == "true"
                   and node.get("package") == ctx.package]
        titles = [node.get("text") for node in visible if node.get("resource-id") == ui.rid("conversation_contact_name")]
        ids = [node.get("resource-id") for node in visible]
        markers = {ui.rid(name) for name in ("newsletter_icon", "newsletter_message_view_count",
                                            "newsletter_quick_forwarding_pill_container_key")}
        if (titles != [ctx.vars["channel"]] or ids.count(ui.rid("entry")) != 1 or
                not markers.intersection(ids) or ui.current() != current):
            raise ValueError()
    except Exception:
        raise AppDriverError("Could not confirm the selected channel. Check the channel on the phone.") from None


def composer_empty(ctx, ui, text):
    """WhatsApp can expose its empty Channel hint as the entry's accessible text."""
    if text == "":
        return True
    channel = ctx.vars.get("channel")
    if not channel or text != "Write an update":
        return False
    # A typed draft can literally say "Write an update". Only accept the idle
    # Channel layout, with the mic visible and the send button absent.
    root = ET.fromstring(ui.d.dump_hierarchy())
    visible = {node.get("resource-id"): node for node in root.iter("node")
               if node.get("visible-to-user") == "true"}
    def value(name, attr):
        node = visible.get(ui.rid(name))
        return node.get(attr) if node is not None else None
    return (value("entry", "text") == text and
            value("conversation_contact_name", "text") == channel and
            any(ui.rid(mark) in visible for mark in
                ("newsletter_icon", "newsletter_message_view_count",
                 "newsletter_quick_forwarding_pill_container_key")) and
            value("voice_note_btn", "enabled") == "true" and
            ui.rid("send") not in visible)


def type_text(ctx):
    # UI.text() returns "" on read errors, so it cannot authorize replacing a draft.
    ui = UI(ctx)
    verify_channel(ctx, ui)
    entry = ui.el("entry")
    try:
        empty = composer_empty(ctx, ui, entry.get_text())
    except Exception as exc:
        raise AppDriverError("cannot read the channel composer. Nothing typed.") from exc
    if not empty:
        raise AppDriverError("channel composer is not empty. Save the draft before trying again.")
    if ctx.vars.get("dry_run"):
        with verified_effect(ctx.device_id, "whatsapp_rehearse_draft", "channel composer",
                             ctx.version, temporary_draft=True):
            entry.set_text(ctx.vars["text"])
            check_prefilled(ctx)
            return send_or_dry_run(ctx)
    entry.set_text(ctx.vars["text"])
    check_prefilled(ctx)
    return send_or_dry_run(ctx)


ADAPTERS = {
    "send_direct": [
        VersionAdapter(">=2.25.0 <2.27.0", [
            prepare_device, open_chat_link, guard_screen, check_prefilled,
            send_or_dry_run, leave,
        ], name="2.25-2.26"),
    ],
    "post_channel": [
        VersionAdapter(">=2.25.0 <2.27.0", [
            prepare_device, open_channel, guard_screen, type_text, leave,
        ], name="2.25-2.26"),
    ],
}
