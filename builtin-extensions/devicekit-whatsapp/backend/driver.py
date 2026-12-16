"""The WhatsApp driver: extension config + adapters turned into send / channel-post / status / feed
operations. Every device touch runs through the ``devicekit_sdk.appdriver`` framework (per-device
adapter resolution, version policy) or the gated ``device_control`` seam.
"""
import json
import re
import threading
from datetime import datetime, timezone

import requests

import devicekit_sdk
from devicekit_sdk import appdriver

from . import adapters, edition

SLUG = "devicekit-whatsapp"
DEFAULT_PACKAGE = "com.whatsapp.w4b"
SUPPORTED_VERSIONS = ">=2.25.0 <2.27.0"      # mirrors device_requirements.supported_versions
DEFAULT_POST_KEY = "piezas"
DEFAULT_SEND_TIME = "07:00"
DEFAULT_TIMEZONE = "America/Caracas"
DEFAULT_CATCH_UP_MINUTES = 120
MAX_TEXT = 4000                               # WhatsApp allows more; a daily post never needs it

log = devicekit_sdk.logger(SLUG)
_busy = set()
_busy_lock = threading.Lock()


# --------------------------------------------------------------------------- config accessors
def cfg():
    return devicekit_sdk.config(SLUG) or {}


def truthy(value):
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


def package():
    return (cfg().get("package") or "").strip() or DEFAULT_PACKAGE


def dry_run():
    """Dry run unless explicitly switched off: a fresh install never sends."""
    value = cfg().get("dry_run")
    return True if value is None or value == "" else truthy(value)


def post_key():
    return (cfg().get("post_key") or "").strip() or DEFAULT_POST_KEY


def channel_name():
    return (cfg().get("channel_name") or "").strip()


def _device_ceilings():
    raw = cfg().get("device_max_versions")
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            return json.loads(raw)
        except Exception:
            log.warning("device_max_versions is not valid JSON; ignoring per-device ceilings")
    return {}


def ceiling_for(device_id):
    per = _device_ceilings()
    if per.get(device_id):
        return str(per[device_id])
    g = cfg().get("max_app_version")
    return str(g).strip() if g else None


def build_driver():
    return appdriver.AppDriver(
        SLUG, package(), adapters.ADAPTERS,
        supported_versions=SUPPORTED_VERSIONS, ceiling_for=ceiling_for)


# --------------------------------------------------------------------------- recipients
def phone_digits(value):
    """International number as WhatsApp links want it: digits only, country code first."""
    digits = re.sub(r"\D", "", str(value or ""))
    if digits.startswith("00"):
        digits = digits[2:]
    if not 8 <= len(digits) <= 15:
        raise ValueError(f"'{value}' is not an international phone number (country code first)")
    return digits


def parse_recipients(raw=None):
    """``'Tía: +58 412 1234567, +1 305 555 0100'`` or one per line → [{name, phone}]."""
    raw = cfg().get("recipients") if raw is None else raw
    if isinstance(raw, list):
        items = raw
    else:
        items = [p for p in re.split(r"[\n,;]+", str(raw or "")) if p.strip()]
    out, seen = [], set()
    for item in items:
        if isinstance(item, dict):
            name, number = str(item.get("name") or ""), item.get("phone")
        else:
            name, _, number = str(item).rpartition(":") if ":" in str(item) else ("", "", item)
        digits = phone_digits(number)
        if digits not in seen:
            seen.add(digits)
            out.append({"name": name.strip(), "phone": digits})
    return out


# --------------------------------------------------------------------------- devices
def resolve_device(device_id=None):
    """The configured device, else the only connected one. Refuses to guess between several."""
    chosen = (device_id or cfg().get("device_id") or "").strip()
    if chosen:
        return chosen
    host = devicekit_sdk.get_host()
    serials = []
    if host is not None and hasattr(host, "get_connected_devices"):
        try:
            serials = list(host.get_connected_devices() or [])
        except Exception:
            serials = []
    if len(serials) == 1:
        return serials[0]
    if not serials:
        raise appdriver.AppDriverError("no device connected; plug in the phone or set device_id")
    raise appdriver.AppDriverError(f"{len(serials)} devices connected; set device_id to pick one")


# --------------------------------------------------------------------------- feed
def fetch_feed(url=None, token=None):
    """GET the feed (``{posts: [...]}`` or the API envelope ``{data: {posts: [...]}}``)."""
    c = cfg()
    url = (url or c.get("feed_url") or "").strip()
    if not url:
        raise ValueError("no feed_url configured")
    token = token if token is not None else (c.get("feed_token") or "")
    headers = {"Accept": "application/json", "User-Agent": "devicekit-whatsapp/1.0"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    resp = requests.get(url, headers=headers, timeout=20)
    if resp.status_code != 200:
        raise RuntimeError(f"feed answered HTTP {resp.status_code}")
    body = resp.json()
    data = body.get("data") if isinstance(body, dict) and isinstance(body.get("data"), dict) else body
    posts = data.get("posts") if isinstance(data, dict) else None
    if not isinstance(posts, list):
        raise RuntimeError("feed has no posts list")
    return data


def pick_post(feed, key=None):
    """The post with this key: ``{key, available, reason, text, ...}``."""
    key = key or post_key()
    matches = [p for p in feed.get("posts") or [] if isinstance(p, dict) and p.get("key") == key]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise ValueError(f"The feed contains several editions for '{key}'.")
    raise LookupError(f"the feed has no post '{key}' (keys: "
                      f"{[p.get('key') for p in feed.get('posts') or [] if isinstance(p, dict)]})")


def clean_text(text):
    text = str(text or "").replace("\r\n", "\n").strip()
    if not text:
        raise ValueError("empty message")
    if len(text) > MAX_TEXT:
        raise ValueError(f"message is {len(text)} characters; the limit here is {MAX_TEXT}")
    return text


def read_edition(key=None, *, now=None, require_date=False):
    from .daily import zone
    local_now = (now or datetime.now(timezone.utc)).astimezone(zone())
    feed = fetch_feed()
    post = pick_post(feed, key)
    return post, edition.assess(feed, post, local_now, require_date=require_date)


def require_edition(report):
    state = report["state"]
    if state == "post_unavailable":
        raise devicekit_sdk.SkipRun(state, report["message"])
    if state not in ("current", "undated"):
        raise devicekit_sdk.BlockRun(state, report["message"])


# --------------------------------------------------------------------------- flows
def _result(result, **extra):
    v = result.get("vars") or {}
    return {"device_id": result["device_id"], "version": result["version"],
            "adapter": result["adapter"], "dry_run": bool(v.get("dry_run")),
            "steps": result["steps"], **extra}


def _run_flow(flow, device_id, variables):
    """Run a flow; after a refusal, go back to the home screen so a dialog the refusal left up
    (the "not on WhatsApp" box) cannot catch the next recipient's link."""
    # Daily ticks, one-off routes and template jobs share this driver. A
    # competing flow must not even press Home on the active phone.
    with _busy_lock:
        if device_id in _busy:
            raise appdriver.AppDriverError("WhatsApp is already using this phone.")
        _busy.add(device_id)
    def dismiss_dialog(ctx):
        try:
            ctx.control.press("home")
        except Exception:  # Best effort; the next link opens the app afresh.
            pass
    try:
        return build_driver().run(flow, device_id, variables=variables, on_refusal=dismiss_dialog)
    finally:
        with _busy_lock:
            _busy.remove(device_id)


def send_direct(device_id, phone, text, dry=None, *, before_send=None):
    """Send ``text`` to ``phone`` from ``device_id`` (dry run per config unless ``dry`` is given).
    Raises an AppDriverError subclass on every refusal; ``adapters.SendUnverified`` after a tap."""
    dry = dry_run() if dry is None else bool(dry)
    digits = phone_digits(phone)
    result = _run_flow("send_direct", device_id, {
        "phone": digits, "text": clean_text(text), "dry_run": dry, "before_send": before_send})
    return _result(result, phone=digits)


def post_channel(device_id, text, channel=None, dry=None, *, before_send=None):
    dry = dry_run() if dry is None else bool(dry)
    name = (channel or channel_name()).strip()
    if not name:
        raise ValueError("no channel_name configured")
    result = _run_flow("post_channel", device_id, {
        "channel": name, "text": clean_text(text), "dry_run": dry, "before_send": before_send})
    return _result(result, channel=name)


def status(device_id=None):
    """Read-only: which device, its WhatsApp version, and whether the driver would drive it."""
    out = {"package": package(), "dry_run": dry_run(), "supported_versions": SUPPORTED_VERSIONS}
    try:
        device_id = resolve_device(device_id)
    except appdriver.AppDriverError as e:
        return {**out, "device_id": None, "ready": False, "problem": str(e)}
    out["device_id"] = device_id
    out["ceiling"] = ceiling_for(device_id)
    try:
        out["version"] = build_driver().check_version(device_id)
        out["ready"] = True
    except appdriver.AppDriverError as e:
        out["version"] = appdriver.installed_version(SLUG, device_id, package())
        out["ready"], out["problem"] = False, str(e)
    return out
