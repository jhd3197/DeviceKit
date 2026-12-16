# Extension Author Guide

DeviceKit is a small core of device-fleet primitives plus optional **extensions**.
This document is the honest, single reference for building one: the manifest
schema, the contribution points, the backend SDK, the permission gate, lifecycle
hooks, install sources, the registry, and — importantly — the constraints you
will hit in production.

> If you only remember one thing: **a DeviceKit extension is backend-first.** Its
> real power is contributing *automation step types*, *fleet-query fields*, and
> *AI tools* that the existing core UI renders for you — a contributed step type
> gets the full AutomationEditor form **with zero frontend code**. Everything an
> extension declares runs in-process with the host's privileges, so safety comes
> from the curated registry, the consent card, and pinned checksums — not from a
> sandbox (see [Security posture](#security-posture--not-a-sandbox)).

The reference extension used throughout this guide is the first builtin,
`devicekit-webhook-notify` — it exercises **every** contribution seam (a step
type, an AI tool, a blueprint, a config schema with a secret, a data table, and
lifecycle hooks). Read it alongside this doc at
`builtin-extensions/devicekit-webhook-notify/`. The three device-facing pack extensions —
`devicekit-browser`, `devicekit-explorer`, `devicekit-notification-capture` — appear as worked
examples for specific seams.

> **Companion docs.** This is the narrative guide. For lookup, use the
> [Manifest Reference](manifest-reference.md) (every `extension.json` field + its rule) and the
> [SDK Reference](sdk-reference.md) (every `devicekit_sdk` export + signature). New here? Start
> with the [First Extension Tutorial](tutorial.md) — scaffold, install, and see a step type render
> in ~10 minutes.

---

## Anatomy of an extension

An extension is a folder (zipped for distribution) with this layout:

```
devicekit-webhook-notify/
  extension.json        # manifest — the only required file (archive root)
  backend/              # a Python package hot-loaded into the running host
    __init__.py
    routes.py           # entry_point blueprint
    steps.py            # step_types contribution
    tools.py            # ai_tools contribution
    models.py           # models contribution (ext_<slug>_* tables)
    notify.py           # plain helper module
    lifecycle.py        # install/uninstall hooks
```

- The archive must carry `extension.json` at its **root**. GitHub zipball nesting
  (a `repo-sha/` prefix) is detected and stripped automatically.
- The `backend/` subtree is extracted to
  `devicekit/extensions/<slug_underscored>/` on the host (dashes in the slug
  become underscores so it is a valid Python package name — e.g.
  `devicekit-webhook-notify` → `devicekit/extensions/devicekit_webhook_notify/`).
  An `__init__.py` is created if the archive did not ship one, and the manifest is
  written into the package as `extension.json`.
- Modules are therefore imported as
  `devicekit.extensions.<slug_underscored>.<module>`. Inside the package, use
  relative imports (`from . import notify`) exactly as the builtin does.
- The `frontend/` half is reserved for a later plan; the current extractor ignores
  it. A DeviceKit extension delivers value through backend contribution points
  that plug into the **existing** core UI.

---

## The `extension.json` manifest

The authoritative, machine-readable contract is served at
`GET /extensions/manifest-spec` (from `extension_manifest.manifest_spec()`) and is
the same validator the installer and the scaffolding CLI's `--validate` run — so
they can never drift. Here is the full surface, annotated:

```jsonc
{
  // ---- required ----
  "name": "devicekit-webhook-notify",   // slug — regex ^[a-zA-Z0-9_-]+$
  "display_name": "Webhook Notifier",
  "version": "1.0.0",                    // loose semver: MAJOR.MINOR[.PATCH][-pre]

  // ---- metadata ----
  "category": "integration",             // automation | monitoring | integration | ai | utility
  "description": "…",
  "author": "Juan Denis",

  // ---- capability declarations (consent + SDK gate) ----
  "permissions": ["network"],            // subset of: adb, device.control, filesystem, network, llm

  // ---- version gate (enforced at install AND update) ----
  "min_devicekit_version": "1.0.0",      // optional
  "max_devicekit_version": "2.0.0",      // optional

  // ---- contribution points (all module:attr refs, all optional) ----
  "entry_point": "routes:bp",            // Flask blueprint, mounted at url_prefix
  "url_prefix": "/extensions/devicekit-webhook-notify",  // default /extensions/<slug>
  "models":     "models:register",       // owns ext_<slug>_* tables
  "step_types": "steps:register",        // automation step types
  "fql_fields": "fields:register",       // fleet-query fields
  "ai_tools":   "tools:register",        // Prompture AI tools

  "lifecycle": { "install": "lifecycle:on_install",
                 "uninstall": "lifecycle:on_uninstall" },

  // ---- settings form ----
  "config_schema": {
    "webhook_url":     { "type": "string", "label": "Webhook URL", "secret": true },
    "default_message": { "type": "string", "label": "Default message", "secret": false }
  }

  // ---- background work + seeded automations (all wired) ----
  // "jobs":      [{ "kind": "myext.poll", "handler": "capture:poll" }],
  // "schedules": [{ "name": "myext-poll", "kind": "myext.poll", "interval_seconds": 60 }],
  // "automation_templates": ["automations/foo.json"],  // relative to the backend dir
  // "contributions": { "nav": [...], "routes": [...], "widgets": [...],
  //                    "command_palette": [...], "page_titles": {...} }
}
```

### Field rules

Every field, its validation rule, and its default is a table in the
**[Manifest Reference](manifest-reference.md)** — the lookup companion to this narrative. The
essentials: `name` / `display_name` / `version` are required and raise immediately if missing;
`name` must match `^[a-zA-Z0-9_-]+$`; every other shape problem is accumulated so you see all of
them at once. Unknown `contributions` kinds are tolerated for forward-compatibility. The error
message always points you back to `GET /extensions/manifest-spec` or this guide.

The `module:attr` convention is used everywhere: `routes:bp` means "attribute `bp`
in module `routes`", resolved under `devicekit.extensions.<slug_underscored>.`.

---

## Contribution points — the differentiators

This is where a DeviceKit extension earns its keep. Each point is a `module:func`
reference in the manifest; the host imports it at activation and wires the result
into a core registry. All of the snippets below are from the webhook-notify
builtin.

### `step_types` — automation steps with free UI

`step_types` points at a zero-arg function returning
`{type_name: {label, category, config, execute}}`. The `execute` value is a
callable with the signature `execute(client, config, device_id) -> output`.

```python
# backend/steps.py
from . import notify


def _execute(client, config, device_id):
    message = config.get("message") or ""
    if not message:
        raise ValueError("message is required")
    url = config.get("webhook_url") or None
    record = notify.send(message, url=url)
    if record["error"]:
        raise Exception(f"Webhook delivery failed: {record['error']}")
    return f"Notified webhook (status {record['status_code']})"


def register():
    return {
        "notify.webhook": {
            "label": "Send Webhook Notification",
            "category": "Notify",
            "config": {
                "message":     {"type": "text", "label": "Message", "required": True},
                "webhook_url": {"type": "text", "label": "Webhook URL (optional override)",
                                "required": False},
            },
            "execute": _execute,
        }
    }
```

The payoff: **DeviceKit's AutomationEditor renders its config form directly from
the `config` metadata in the step registry.** Contributing a step type gets you a
fully-wired editor UI with **zero frontend code**. The host merges your entries
with the core `STEP_TYPES` (`step_type_registry()`), strips the `execute` callable
when serializing metadata to the editor (`get_step_types()`), and dispatches to
your `execute` when the step runs. `execute` must be callable or registration
raises. Registered step types are tracked per-slug and removed on disable/uninstall.

### `fql_fields` — make your data queryable via FQL

`fql_fields` points at a function returning `{field_name: {resolver, description}}`.
The `resolver` is a callable `resolver(device) -> value`; it becomes a queryable
field in DeviceKit's Fleet Query Language.

```python
# backend/fields.py
def _last_notified(device):
    # look up your ext_<slug>_* table, or compute from device state
    return device.get("last_notified_at", 0)


def register():
    return {
        "last_notified": {
            "resolver": _last_notified,
            "description": "Unix time of the last webhook notification for this device.",
        }
    }
```

Once registered, `last_notified` joins `SUPPORTED_FIELDS` and can be used in FQL
expressions like `last_notified < 1700000000`. The `resolver` must be callable or
registration raises. Fields are tracked per-slug and removed on disable/uninstall.

### `ai_tools` — extend the per-device AI assistant

`ai_tools` points at a function that **receives an AI binder** and registers tools
with the `@ai.tool` decorator. Each tool is bound into **every per-device Prompture
`ToolRegistry`**, namespaced `<slug_underscored>__<name>`.

```python
# backend/tools.py
from . import notify


def register(ai):
    @ai.tool
    def send_notification(message: str) -> str:
        """Send a notification message to the configured team webhook (Slack/Discord)."""
        record = notify.send(message)
        return (f"Sent (status {record['status_code']})"
                if not record["error"] else f"Failed: {record['error']}")
```

The tool's `__name__` becomes the tool name and its docstring becomes the tool
description, so this one binds as `devicekit_webhook_notify__send_notification`.
Obtain the binder via `devicekit_sdk.ai(slug)` (the host passes it to your
`register` for you).

### `entry_point` — a Flask blueprint

`entry_point` (`module:attr`) is a Flask `Blueprint`, mounted at `url_prefix`
(default `/extensions/<slug>`). It is imported from the extension package and
registered on the live app.

```python
# backend/routes.py
from flask import Blueprint, jsonify, request
from . import notify

bp = Blueprint("devicekit_webhook_notify", __name__)


@bp.route("/ping")
def ping():
    configured = bool(notify.resolve_webhook_url())
    return jsonify({"ok": True, "configured": configured})


@bp.route("/test", methods=["POST"])
def test_send():
    data = request.get_json(silent=True) or {}
    message = (data.get("message")
               or notify.devicekit_sdk.config(notify.SLUG).get("default_message")
               or "DeviceKit test notification")
    record = notify.send(message, url=data.get("webhook_url"))
    code = 200 if not record["error"] else 502
    return jsonify(record), code
```

The host attaches a **status guard** to every blueprint automatically — see
[The status guard](#the-status-guard--enabledisable). A blueprint failure at
activation is **fatal** (it flips the extension row to `error`); everything else is
best-effort.

#### Device-scoped API convention (`/ext/<slug>/devices/<device_id>/…`)

An extension that acts on a specific device should mount at **`/ext/<slug>`** (set
`url_prefix` to `/ext/<slug>`) and address devices with a **`device_id` path
segment**, mirroring core device routes:

```
POST   /ext/<slug>/devices/<device_id>/<verb>
GET    /ext/<slug>/devices/<device_id>/<noun>
```

Extensions never invent their own device addressing — the `device_id` is the same
id core routes use (`devicekit_sdk.devices.get(device_id)` resolves it), and all
hardware access goes through the permission-gated `devicekit_sdk.device_control`
(or, for a device with an agent, the agent's own HTTP API). This is the convention
the pack extensions follow: `devicekit-browser`
(`POST /ext/devicekit-browser/devices/<id>/goto`), `devicekit-explorer`
(`DELETE /ext/devicekit-explorer/devices/<id>/files`), and
`devicekit-notification-capture`
(`GET /ext/devicekit-notification-capture/devices/<id>/notifications`). Fleet-level
routes that are not about one device (e.g. browser's `/pools`) live directly under
the prefix. The default `url_prefix` remains `/extensions/<slug>` for extensions
that don't need device addressing (e.g. the webhook notifier's settings routes).

### `models` — owned data tables (`ext_<slug>_*`)

`models` points at a function that **receives the SDK `db`** and defines the
extension's tables on the shared metadata. Table names **MUST** be prefixed
`ext_<slug>_` with dashes converted to underscores (the exact prefix is
`extension_manifest.table_prefix(slug)`), because that is the prefix the host
drops on `uninstall?purge`.

```python
# backend/models.py
from sqlalchemy import Table, Column, String, Float, Integer, Text

_TABLE_NAME = "ext_devicekit_webhook_notify_deliveries"
_table = None


def register(db):
    """Called at activation. Defines the deliveries table on the shared metadata (idempotent)."""
    global _table
    md = db.Base.metadata
    if _TABLE_NAME in md.tables:
        _table = md.tables[_TABLE_NAME]
    else:
        _table = Table(
            _TABLE_NAME, md,
            Column("id", String, primary_key=True),
            Column("text", Text),
            Column("status_code", Integer),
            Column("error", Text),
            Column("sent_at", Float),
        )
    return _table


def deliveries_table():
    if _table is None:
        raise RuntimeError("deliveries table not registered yet")
    return _table
```

The host calls your `register(db)`, then `db.create_all()`, so missing
`ext_<slug>_*` tables are created at install/activation. **Model registration is a
hard failure** (tables must exist); the other contribution points are best-effort.
Keep `register` idempotent — it runs at every activation (install, enable, and
boot), so guard against redefining a `Table` that is already on the metadata, as
shown above.

You can define tables with SQLAlchemy Core (`Table`, as above) or declaratively on
`db.Base`. Read/write rows through a short-lived session:

```python
from .models import deliveries_table
import devicekit_sdk

with devicekit_sdk.db.session() as s:
    s.execute(deliveries_table().insert().values(**record))
```

### `jobs` & `schedules` — background work (plan 05)

Declare durable job kinds and periodic schedules in the manifest as **inline lists**:

```jsonc
"jobs":      [{ "kind": "myext.poll", "handler": "capture:poll" }],
"schedules": [{ "name": "myext-poll", "kind": "myext.poll",
               "interval_seconds": 60, "startup_delay_seconds": 20, "max_attempts": 1 }]
```

Each `handler` is a `module:func` resolving to `handler(job_dict) -> result` (the dict
carries your `payload`). A schedule enqueues its `kind` every interval; the cursor and
timing survive restarts. Schedules are **owned by the extension**: disable pauses them,
enable resumes them, uninstall deletes them. The scheduler tick is ~15 s, so effective
cadence floors around 15–30 s — poll at that granularity, and for low-latency waits (e.g.
OTP) poll the source directly inside a step/tool. You can also enqueue ad-hoc work with
`devicekit_sdk.jobs.enqueue(kind, payload=...)`.

### `automation_templates` — seeded automations

List JSON automation files (paths **relative to the extracted backend dir**, so ship them
under `backend/…`):

```jsonc
"automation_templates": ["automations/otp-login.json"]
```

Each file is an exported automation with `name`, `description`, `tags` and
linear `steps` or a visual `graph`. Manual graphs are validated and preserved.
Invalid graphs and templates declaring cron, webhook or event triggers are
skipped with a warning. Add automatic triggers in the editor after review.
At activation the
host seeds it as a real automation tagged `ext:<slug>` for provenance — **idempotently** (safe
on every boot/enable; it won't duplicate), left in place on disable, and **removed on
uninstall**. Great for shipping a ready-made flow users can run or fork (the browser pack ships
an "open, assert, screenshot"; notification-capture ships the OTP-login skeleton).

---

## Extension dependencies — compose, don't reimplement (plan 17)

An extension can depend on **and call** another. That's how `devicekit-serp` is ~150 lines: it owns
no device code and runs its searches through `devicekit-browser`'s pool-routed `fetch`. Without the
dependency mechanism it would have to re-implement CDP-over-adb — the exact duplication this
prevents.

**1. Declare the dependency — `requires_extensions`** (consumer side). A map of sibling slug →
loose version range (`>=`, `>`, `<=`, `<`, `==`, bare ⇒ `>=`, `*`/empty ⇒ any; space/comma-joined
constraints are ANDed):

```jsonc
"requires_extensions": { "devicekit-browser": ">=0.1.0" }
```

Enforced at **install and update** (`assert_required_extensions`): install is refused, before
anything is written, if the sibling is missing or its version is out of range — a loud, early
failure instead of a mystery `503` mid-automation. Preview folds any unmet dependency into its
`warnings`, and installing from the registry pulls the chain in first.

**2. Expose a surface — `provides`** (provider side). A `module:attr` whose function gets an
`sdk.provides(slug)` binder and registers the curated callables siblings may use — separate from
`ai_tools`, so you choose exactly what siblings can reach:

```python
# backend/api.py                      # manifest: "provides": "api:register"
def fetch(pool="default", url=None, fmt="html"):
    ...
    return {"device_id": device_id, "url": url, fmt: body}

def register(api):
    api.method(fetch)
```

**3. Call it — `sdk.extension(slug)`** (consumer side):

```python
import devicekit_sdk

browser = devicekit_sdk.extension("devicekit-browser")
result = browser.fetch(pool="default", url=search_url)   # in-process; no HTTP hop
html, served_by = result["html"], result["device_id"]
```

The call dispatches **in-process** but through a lookup that respects the sibling's status guard:
if `devicekit-browser` is disabled at runtime, the call raises `ExtensionUnavailable` — the
dependent should catch that and degrade, not crash. `extension(slug).available()` is a cheap
pre-check. It is *not* a raw module import — the sibling's internals stay private (this is why it's
a seam, not an `import`; see [ADR 0001](../adr/0001-in-process-extensions.md)).

**Lifecycle graph.** Uninstalling a depended-on extension is **blocked** while an active dependent
still requires it (`DELETE /extensions/<slug>` → `409`; `?force=1` overrides). Disabling one only
**warns** — dependents keep running and degrade via `ExtensionUnavailable`. Uninstall the dependents
first, or force.

Full field rules: [Manifest Reference](manifest-reference.md#extension-dependencies). SDK
signatures: [SDK Reference](sdk-reference.md#sibling-extensions-plan-17).

---

## App-driver extensions: provision and drive a third-party app (plan 18)

An **app-driver** extension automates an app it doesn't control — an app it can't ship (licensing,
staleness) and whose UI drifts across releases. Two hard truths follow, and the
`devicekit_sdk.appdriver` framework answers both so your extension stays a thin adapter layer.
`devicekit-vpn` (ExpressVPN) is the worked example.

Declare the target app with `device_requirements`:

```json
"device_requirements": {
  "package": "com.expressvpn.vpn",
  "supported_versions": ">=12.0.0 <14.0.0",
  "provision": "user_supplied_apk"
}
```

This is **surfaced on the consent card** (the install preview shows "drives `com.expressvpn.vpn`;
you must supply an APK") but is **not** enforced at install — the app may legitimately be absent
until the user provisions it. It's enforced at *drive time*.

### 1. Provision — get the app there, at a known build

The user uploads the APK once (into config, e.g. `apk_b64` + `apk_sha256`). `appdriver.provision`
verifies the pinned sha256, installs it (`adb install -r`), reads back the installed `versionName`,
and records the outcome in your `ext_<slug>_provisioned` table:

```python
from devicekit_sdk import appdriver

def provision(device_id):
    cfg = devicekit_sdk.config(SLUG)
    return appdriver.provision(SLUG, device_id, package="com.expressvpn.vpn",
                               apk_b64=cfg["apk_b64"], expected_sha256=cfg["apk_sha256"],
                               expected_version=cfg.get("apk_version"))
```

A checksum mismatch **refuses to install** (same posture as extension-archive pinning). `provision`
is a natural gated AI tool + step type. `models.register` just calls `appdriver.provisioned_table(SLUG)`
so the ledger table exists.

### 2. Version adapters — the drift answer

The unit is an **adapter**, not a selector map: a named flow (`connect`, `disconnect`, `status`)
bound to a **version range**, defined as an *ordered list of steps*. Two adapters for one flow can
differ in selectors, step count, **and** order — because a new version can add a whole step (a
consent dialog), not just move a button:

```python
from devicekit_sdk.appdriver import VersionAdapter, AppDriver, open_app, tap, tap_if_present, wait_for

ADAPTERS = {"connect": [
    VersionAdapter(">=12.0.0 <13.0.0", [open_app(), tap("Connect"), wait_for("Connected")], name="12.x"),
    VersionAdapter(">=13.0.0 <14.0.0", [open_app(), tap("Connect"),
                                        tap_if_present("Allow"),          # 13.x added this dialog
                                        wait_for("Connected")], name="13.x"),
]}
driver = AppDriver(SLUG, "com.expressvpn.vpn", ADAPTERS, supported_versions=">=12.0.0 <14.0.0")
driver.run("connect", device_id)
```

`run` resolves the adapter **per device per call** from the device's installed version, so a fleet
where phone A runs 12.x and phone B runs 13.x Just Works — each gets its own adapter. **No match
fails loud** (`NoAdapterError`), never a blind tap: a silent no-op on a drifted app is the failure
this design exists to prevent. Shipping support for a new app version = adding an adapter + bumping
`supported_versions`; it rides the normal extension-update flow, no host change.

### 3. Version policy — "this device can't go above X"

Pin a device (or the fleet) to a ceiling via config, wired through `ceiling_for`:

```python
driver = AppDriver(SLUG, PKG, ADAPTERS, supported_versions=">=12.0.0 <14.0.0",
                   ceiling_for=appdriver.make_ceiling_resolver(lambda: devicekit_sdk.config(SLUG)))
```

If a device's installed version exceeds its ceiling, `run` refuses with `VersionPolicyError`
(distinct from a missing adapter) rather than driving with a newer adapter. `appdriver.reprovision`
is the optional, gated remediation (uninstall + reinstall the pinned build — a downgrade). The
ceiling is *declared* policy the driver enforces; it can't block an OS-level update.

**Three distinct "unsupported" outcomes, each with a clear message and none of which taps:**
*no adapter* (`NoAdapterError` — not taught this version), *over policy ceiling*
(`VersionPolicyError` — device pinned below installed), and *outside supported range*
(`AppVersionUnsupported` — app too old/new for the extension entirely). Plus `AppNotInstalled`
when the app isn't provisioned.

### Verify the effect, not just the UI

For something like VPN, the app's own UI can't prove you're connected *to the right country* — so
verify the real effect. `devicekit-vpn` has the device fetch its public IP + geo (`curl` on-device)
and compares the exit country to an allow-list; its shipped `automation_template`
(`VPN Egress Check`) does status → verify-egress → reconnect-if-wrong → re-verify → screenshot
evidence. A wrong adapter/version raises and fails the run loud, which alerts via the notification
bus — it does not tap blindly.

Full API: [SDK Reference → appdriver](sdk-reference.md#appdriver-app-driver-framework-plan-18).
Manifest key: [Manifest Reference → App-driver requirements](manifest-reference.md#app-driver-requirements).

---

## Frontend contributions (nav, routes, widgets)

Extensions declare UI **declaratively** in the manifest's `contributions` block. The backend
merges every active extension's block into one envelope at `GET /extensions/contributions`;
the React app fetches it (and re-fetches after install/enable/disable) and renders the
contributed nav items, routes, widgets, and page titles dynamically — no edits to `App.jsx`.

```jsonc
"contributions": {
  "nav":     [{ "id": "webhook-notify", "label": "Webhook Notify",
                "route": "/x/webhook-notify", "section": "Extensions",
                "icon": "<svg …>…</svg>" }],
  "routes":  [{ "path": "/x/webhook-notify", "component": "WebhookNotifyPage" }],
  "widgets": [{ "slot": "dashboard.top", "component": "WebhookNotifyWidget" }],
  "page_titles": { "/x/webhook-notify": "Webhook Notify" }
}
```

| Kind | Shape | Renders |
|------|-------|---------|
| `nav` | `{id, label, route, section, icon}` | sidebar (core wins on route collision; `section` defaults to "Extensions") |
| `routes` | `{path, component}` | a route wrapped in a per-extension error boundary |
| `widgets` | `{slot, component}` | every `<ExtensionSlot name="…">` matching the slot |
| `page_titles` | `{ "/path": "Title" }` | `document.title` for that path |

Seed widget slots: `dashboard.top`, `node-detail.tabs`, `run-detail.panels`, `settings.panels`.

**Delivery model (ServerKit ADR 0001, option c).** Only **builtin** extensions ship frontend
code — it compiles into the app bundle. Third-party extensions contribute backend + step
types only (a step type needs zero frontend code: the editor auto-renders its config form).
`icon` is an inline SVG string, sanitized (`sanitizeSvgInner`) before injection.

**Builtin frontend layout.** `builtin-extensions/<slug>/frontend/index.jsx` is the **source of
truth**. It exports the components named by the manifest's `component` strings, plus a
`contributions` object mirroring the manifest (used as an offline fallback). Import shared host
code only from the stable `devicekit-sdk` alias:

```jsx
import { api, subscribeToEvents, StreamCanvas, useMjpegStream, useNavigate } from 'devicekit-sdk'

export const contributions = { nav: [...], routes: [...], widgets: [...], page_titles: {...} }
export function WebhookNotifyPage() { /* … */ }
export function WebhookNotifyWidget() { /* … */ }
```

The source is synced into the tracked artifact `frontend/src/extensions/<slug>/` (which Vite's
build-time glob imports) by a script; CI enforces no drift:

```bash
node scripts/sync-builtin-frontends.mjs          # write the synced copies
node scripts/sync-builtin-frontends.mjs --check  # CI drift gate (also: npm run sync:builtins:check)
```

The `devicekit-sdk` surface is **versioned** (`SDK_VERSION`), mirrored by the backend constant
`devicekit.mixins.extensions.SDK_VERSION` and asserted equal by a test. Internal `src/`
restructures never break extensions — only the SDK surface is contract.

---

## The backend SDK (`devicekit_sdk`)

Depend on the SDK, not on host internals. The host wires itself into the SDK at
boot (`set_host`), and every façade call routes to the live `Client`. Import only
from `devicekit_sdk`; never reach into `devicekit.*`.

```python
import devicekit_sdk
from devicekit_sdk import db, logger, config, broadcast, devices, device_control, \
    register_step_type, register_fql_field, ai, require_permission, PermissionDenied
```

Every export, its exact signature, and the permission each `device_control` method requires is a
lookup table in the **[SDK Reference](sdk-reference.md)**. In brief, the surface is: `db` (the
persistence seam), `logger`, `config` (in-process view with secrets), `broadcast`, `devices`
(read-only fleet accessors), `device_control` (permission-gated — below), `register_step_type` /
`register_fql_field`, `ai` (the AI-tool binder), `jobs` (plan 05 background work), `notify`
(plan 06 bus), and `require_permission` / `permissions` / `PermissionDenied` (the gate). All
contribution registrations are tracked per-slug and torn down on disable/uninstall.

### `device_control` — the gated device surface

`device_control(slug, device_id)` returns an object whose methods route to the
host and are **permission-gated**:

```python
dc = devicekit_sdk.device_control("my-ext", device_id)
dc.tap(x, y)          # requires "device.control"
dc.press(key)         # requires "device.control"
dc.screenshot()       # requires "device.control"
dc.shell("pm list packages")           # requires "adb" (raw shell)
dc.forward(9300)                       # requires "adb" — adb forward tcp:9300 -> a device socket
dc.remove_forward(9300)                # requires "adb"
```

`tap`/`press`/`screenshot` require the `device.control` permission; `shell` (raw
adb shell), `forward`, and `remove_forward` require `adb`. `forward(local_port,
remote="localabstract:chrome_devtools_remote")` sets up an `adb forward` (the CDP
socket by default — that is exactly how `devicekit-browser` reaches Chrome).
Undeclared use raises `PermissionDenied`.

Errors from a blueprint follow the house convention:
`return jsonify({'error': 'message'}), status`.

---

## Permissions & the gate

`permissions` in the manifest is both a **consent step** at install and an
**enforced gate** at call time. The known capabilities are:

| Permission | Grants |
|---|---|
| `adb` | Raw adb shell (`device_control(...).shell(...)`). |
| `device.control` | Tap / press / screenshot on a device. |
| `filesystem` | Host filesystem access. |
| `network` | Outbound network (e.g. the webhook POST). |
| `llm` | LLM / AI calls. |

The gate is **declaration-based**: `require_permission(slug, cap)` looks up the
installed row's declared permissions and raises `PermissionDenied` unless `cap` is
present. The webhook helper gates its send:

```python
from devicekit_sdk import require_permission

def send(text, url=None):
    require_permission("devicekit-webhook-notify", "network")  # declared in the manifest
    ...
```

**Be honest: this is NOT a sandbox.** Extensions run in-process with the host's
full privileges. The gate is an honest guardrail against *accidental undeclared*
use — nothing stops determined code from calling host internals directly. Real
safety comes from three other things: the **curated registry**, the **consent
card** the user approves (which shows exactly the permissions you declared), and
the **pinned sha256** that guarantees installed bytes equal previewed bytes.
Under-declaring or over-declaring both read badly at the consent step. Permissions
the host does not recognize surface as an "unknown" badge on the consent card
(`permissions.unknown_permissions`).

---

## Lifecycle hooks

Declared under `lifecycle` as `phase -> "module:func"`, resolved under the
extension package. Hooks are **best-effort — failures are logged and swallowed**;
they are convenience, not correctness.

```python
# backend/lifecycle.py
import devicekit_sdk

SLUG = "devicekit-webhook-notify"
log = devicekit_sdk.logger(SLUG)


def on_install(client):
    log.info("Webhook Notifier installed. Set 'webhook_url' in the extension config to enable delivery.")


def on_uninstall(client, purge=False):
    log.info(f"Webhook Notifier uninstalled (purge={purge}).")
```

- `install` runs **after** files are extracted and the blueprint/contributions are
  wired (at install time only, not at every boot).
- `uninstall` runs **before** files are removed and receives a `purge` kwarg
  indicating whether the caller asked to drop the extension's data.
- The host forwards only the kwargs your hook actually declares (via signature
  inspection), so `on_install(client)` and `on_uninstall(client, purge=...)` both
  work — the first positional arg is always the DeviceKit `Client`.

---

## Config (`config_schema`)

Declare a `config_schema` and the settings are stored per-extension and exposed
through the API. Each field is `{type, label, secret?, ...}`:

```jsonc
"config_schema": {
  "webhook_url":     { "type": "string", "label": "Webhook URL", "secret": true },
  "default_message": { "type": "string", "label": "Default message", "secret": false }
}
```

- Read config in your backend with `devicekit_sdk.config(slug)` — this is the
  **in-process view that includes secret values**, which is what a running
  extension needs.
- Fields marked `"secret": true` are **masked in every API response** (`GET
  /extensions/<slug>`, `GET /extensions/<slug>/config`) — the value serializes as
  `••••••`. The raw secret never leaves the process via the API; it is only
  available in-process through `devicekit_sdk.config()`.
- Update config with `PUT /extensions/<slug>/config` (a JSON object of
  `field -> value`, merged into the stored config).

```python
webhook_url = devicekit_sdk.config("devicekit-webhook-notify").get("webhook_url", "")
```

---

## The status guard & enable/disable

Every extension blueprint gets an automatic `before_request` **status guard**.
The in-DB `status` is authoritative:

- `active` → routes serve normally.
- `disabled` / `error` / uninstalled → routes return **503** with
  `{"error": "...", "status": "..."}`.

This means disabling an extension **actually stops serving it without a restart**,
even though Flask cannot unregister a blueprint from a running app. Reinstall in a
running process gets a fresh unique blueprint name (`ext_<slug>_<seq>`) so it never
collides with a same-named blueprint Flask still holds.

- **`POST /extensions/<slug>/disable`** sets status `disabled`, deregisters the
  in-memory contribution points (step types, FQL fields, AI tools — plain dicts,
  removed instantly), and leaves the blueprint mounted but serving 503.
- **`POST /extensions/<slug>/enable`** sets status `active` and **re-registers**
  the contribution points (the blueprint was never removed, so it just starts
  passing the guard again).

### Boot loader + self-heal

At boot, `load_all_extensions(app)` runs after core blueprints register (the app
is not yet serving, so registration is normal):

1. **Self-heal (`repair_missing_extensions`)** — for any installed row whose
   extracted package is missing (e.g. after an image rebuild), it re-installs from
   `builtin-extensions/` (source `builtin`) or re-downloads from `source_url`
   (source `url`/`registry`). If there is no re-install source, the row is flagged
   `error` with "re-upload" guidance.
2. **Hot-load** — every `active`/`disabled` extension is re-activated from its
   stored manifest (contributions re-registered, blueprint re-mounted). A failure
   flips that row to `error` with the message, without taking down the rest.

Because the installed **row** (with the full verbatim manifest and pinned sha256)
is the source of truth, the platform survives restarts without re-reading extracted
files.

---

## Install sources & the API surface

All sources funnel through one pipeline (`_install_from_buffer`) so behavior is
identical: read manifest → `validate_manifest` → `assert_devicekit_compatible` →
persist the row (status `active`) → extract with Zip-Slip defense → hot-load. If
hot-load fails, the row flips to `error` and the error is surfaced.

### The full route list (`routes/extensions.py`)

| Method & path | Purpose |
|---|---|
| `GET /extensions` | List installed extensions (`{extensions, count}`). |
| `GET /extensions/manifest-spec` | The machine-readable manifest contract. |
| `GET /extensions/registry` | Browse the registry, enriched with local install state. `?refresh=1` forces a re-fetch. |
| `GET /extensions/updates` | Installed versions that have a newer registry version. |
| `POST /extensions/preview` | Consent preview — resolve a `url`/`path` to manifest + pinned `sha256` without installing. |
| `POST /extensions/install` | Install by `slug` (registry), `url`, or `path`; accepts `sha256`, `force`. |
| `POST /extensions/install-local` | Zip a working tree on the host by `path` and install it (dev loop; `force` defaults true). |
| `POST /extensions/install-upload` | Install an uploaded zip (multipart field `file`). |
| `GET /extensions/<slug>` | Get one extension (config secrets masked). |
| `DELETE /extensions/<slug>` | Uninstall. `?purge=1` also drops `ext_<slug>_*` tables. |
| `POST /extensions/<slug>/update` | Reinstall at the registry's current (pinned) version. |
| `POST /extensions/<slug>/enable` | Enable (status `active`). |
| `POST /extensions/<slug>/disable` | Disable (status `disabled`, 503 without restart). |
| `GET /extensions/<slug>/config` | Read config (secrets masked). |
| `PUT /extensions/<slug>/config` | Merge a JSON object into the stored config. |

### The preview / consent flow (sha256 pinning)

`POST /extensions/preview` with `{"url": ...}` or `{"path": ...}` resolves and
downloads the source, reads the manifest, validates it, and returns a consent card:

```jsonc
{
  "slug": "devicekit-webhook-notify",
  "display_name": "Webhook Notifier",
  "version": "1.0.0",
  "category": "integration",
  "description": "…",
  "permissions": ["network"],          // exactly what the user consents to
  "contributions": { … },
  "config_schema": { … },
  "source_url": "https://…",
  "sha256": "…",                        // pin the install to these bytes
  "warnings": [ "…already installed…", "…version-gate mismatch…" ]
}
```

Pass the returned `sha256` back to `POST /extensions/install` (`{"url": ...,
"sha256": ...}`) and the installer **hard-fails on any mismatch** (case-insensitive,
before extraction) — so what installs is byte-identical to what was previewed and
consented to.

### Install source summary

| Source | How | Endpoint |
|---|---|---|
| Registry slug | Curated index; bundled entries come from `builtin-extensions/`, others download from the entry's pinned `source` + `sha256`. | `POST /extensions/install` with `{"slug": ...}` |
| URL (GitHub / release / zip) | Paste a URL; optionally pin `sha256`. GitHub zipball nesting handled. | `POST /extensions/install` with `{"url": ...}` |
| Uploaded zip | Multipart upload. | `POST /extensions/install-upload` |
| Local path (dev) | Host path zipped in memory (dev junk like `.git`/`node_modules`/`__pycache__` skipped) and pushed through the same pipeline. | `POST /extensions/install-local` with `{"path": ...}` |
| Builtin | In-repo `builtin-extensions/<slug>` installed via the registry entry's `bundled` flag. | `install_builtin_extension(slug)` (via registry install) |

Zip-Slip is rejected on every entry (absolute paths, drive letters, `..`, and any
entry escaping the destination). A `requirements.txt` inside an extension is **not**
pip-installed unless the operator opts in — see [Security posture](#security-posture--not-a-sandbox).

### Uninstall: keep vs purge

`DELETE /extensions/<slug>` defaults to **keep-data**: it runs the `uninstall`
hook, deregisters contributions, removes the extracted files, and deletes the
installed row — but **leaves `ext_<slug>_*` tables intact**. Add `?purge=1` to also
drop exactly those tables (the `purge=True` value is forwarded to your `uninstall`
hook first).

### Updates

`GET /extensions/updates` compares installed versions to the registry.
`POST /extensions/<slug>/update` reinstalls at the registry's current version
(force reinstall, pinned to the registry entry's checksum). The version gate is
re-checked on update, not just at first install.

---

## The registry (`devicekit-extensions`)

The curated index lives in the `devicekit-extensions` repo as an `index.json`.
`extension_registry.py` fetches it with an in-memory TTL cache
(`DEVICEKIT_REGISTRY_TTL`, default 3600s) and an offline fallback chain:
**remote → last-good cache → bundled copy**. A refresh **never raises** — a network
failure keeps serving the last good data — and `source_label()` reports where the
current data came from (`remote` / `cache` / `bundled`).

`DEVICEKIT_REGISTRY_URL` semantics (matching ServerKit):

| Value | Behavior |
|---|---|
| **unset** | The public registry (`https://raw.githubusercontent.com/jhd3197/devicekit-extensions/main/index.json`). |
| **set but empty** | Disabled / air-gapped — the bundled copy only (also how tests stay offline). |
| **set to a URL** | That URL. |

Each registry entry surfaces a fixed field set: `slug`, `display_name`,
`description`, `version`, `category`, `author`, `first_party`, `bundled`,
`permissions`, `min/max_devicekit_version`, `requires`, `source`, `sha256`, `repo`,
`homepage`, `logo`, `screenshots` (anything else is stripped). Entries flagged
`bundled` install from `builtin-extensions/`; the rest download from the entry's
pinned `source` and are verified against its `sha256`. `requires` mirrors the
manifest's [`requires_extensions`](#extension-dependencies--compose-dont-reimplement-plan-17)
so the marketplace shows "requires devicekit-browser" and a registry install pulls the
whole chain in first (`install_deps=True`, on by default).

---

## Scaffolding CLI

`backend/scripts/new_extension.py` scaffolds and validates extensions using the
**same** `validate_manifest` rules the installer enforces (so the CLI and pipeline
never drift):

```bash
# Scaffold a manifest-only extension in the current directory
python scripts/new_extension.py my-extension

# Scaffold with a backend/ package wired to the SDK (blueprint + step type + lifecycle)
python scripts/new_extension.py my-extension --backend

# Scaffold under builtin-extensions/ (for an in-repo builtin)
python scripts/new_extension.py my-extension --builtin --backend

# Validate an existing extension (dir or extension.json) — same rules as install
python scripts/new_extension.py --validate builtin-extensions/devicekit-webhook-notify
```

- The slug is checked against `SLUG_RE` before anything is written; the CLI refuses
  to overwrite an existing directory.
- `--backend` writes `backend/__init__.py`, `routes.py` (a `/ping` blueprint),
  `steps.py` (a sample step type), and `lifecycle.py`, plus a manifest wiring them
  up (`entry_point`, `step_types`, `lifecycle`).
- The CLI prints the exact `curl` to install what it scaffolded —
  `install-local` for a working-tree extension, or the bundled `install` for a
  `--builtin` one.
- `--validate` exits non-zero and prints the validation error on failure — use it
  in CI to catch malformed manifests before a failed install.

---

## Recipe: convert a core feature into a builtin extension

The webhook notifier is the worked example: a self-contained feature (post to a
webhook) that lives entirely in an extension while plugging into core surfaces.
The general recipe:

1. `python scripts/new_extension.py <slug> --builtin --backend` to scaffold under
   `builtin-extensions/<slug>/`.
2. Move the feature's logic into a plain helper module (like `notify.py`) that
   imports only from `devicekit_sdk`.
3. Expose it through the contribution points that fit:
   - an **automation step type** (`steps.py`) so users can drop it into automations
     with a free editor form;
   - an **AI tool** (`tools.py`) so the assistant can invoke it per-device;
   - a **blueprint** (`routes.py`) for a health/test HTTP surface;
   - a **`models.py`** owning an `ext_<slug>_*` table if it needs to persist data;
   - **lifecycle hooks** for install/uninstall messaging or seeding.
4. Declare `config_schema` for any settings (mark secrets `secret: true`), and
   declare the minimal `permissions` the feature actually uses.
5. Validate: `python scripts/new_extension.py --validate builtin-extensions/<slug>`.
6. Install through the real pipeline:
   `curl -X POST localhost:5050/extensions/install-local -d '{"path": ".../builtin-extensions/<slug>"}'`.

### The webhook-notify walkthrough

Trace how the pieces connect in `devicekit-webhook-notify`:

- **`notify.py`** is the single source of behavior: `send(text, url=None)` gates on
  `network`, resolves the webhook URL from config, POSTs a `{"text": ...}` payload,
  records the delivery into `ext_devicekit_webhook_notify_deliveries`, and
  broadcasts an `extension_event` SSE. Delivery failures are recorded, not raised.
- **`steps.py`** wraps `notify.send` as the `notify.webhook` step type — its `config`
  metadata (a required `message`, an optional `webhook_url`) becomes the
  AutomationEditor form automatically.
- **`tools.py`** wraps `notify.send` as `send_notification`, bound into every
  per-device Prompture registry as
  `devicekit_webhook_notify__send_notification`.
- **`routes.py`** exposes `/ping` (is a URL configured?) and `POST /test`
  (send a one-off), both status-guarded.
- **`models.py`** defines the deliveries table on the shared metadata, created at
  install and dropped only on `uninstall?purge`.
- **`lifecycle.py`** logs install/uninstall messages (best-effort).
- **`extension.json`** declares just `network`, wires all five refs, and defines a
  two-field `config_schema` with the webhook URL marked `secret`.

One helper, five seams, and the whole thing plugs into automations, the AI
assistant, FQL-adjacent data, and an HTTP surface — with no frontend code.

---

## Security posture / not-a-sandbox

Be clear-eyed about the trust model:

- **Extensions run in-process** with the host's full privileges. The permission
  gate is *declaration-based* enforcement, not isolation — it prevents accidental
  undeclared capability use, nothing more.
- Safety is layered from things that *do* hold: a **curated registry**, a
  **consent card** the user approves (showing exactly the declared `permissions`),
  and a **pinned sha256** that guarantees installed bytes equal previewed bytes.
- **Zip-Slip is rejected** on every archive entry (absolute paths, drive letters,
  `..`, destination escapes).
- **Pip is gated.** An extension may ship `requirements.txt`, but the host will
  **not** run pip unless the operator sets `DEVICEKIT_ALLOW_EXTENSION_PIP` to
  `1`/`true`/`yes` — because pip runs arbitrary code at install time with the
  backend's privileges. Otherwise the installer logs the skipped requirements and
  tells the operator to review and install them manually if trusted.

If you need a hard security boundary, an extension is not it — treat installing one
with the same caution as running any third-party code on the host.
