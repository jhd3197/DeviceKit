# Cleaner

Finds apps you probably don't want on a connected phone and removes the ones you tick: games that
installed themselves, carrier ad apps, apps nobody opens.

It is a cleaner, not an antivirus. It does not look for malware.

You get a **Cleaner** page in the sidebar (`/x/cleaner`) and a Cleaner section on each device page.

## What it does

1. **Scan.** Reads the phone over adb in about ten seconds. It never touches the screen and changes
   nothing.
2. **Group.** Every app it suggests comes with the reason in plain words.

   | Group | What lands in it | Ticked for you |
   | --- | --- | --- |
   | Installed itself | From an app store, never opened, and nobody had the store open when it arrived | Yes, when the phone still knows how it arrived or it came through the phone maker's store |
   | Ad apps | On the list in `backend/data/ad_apps.json` | Yes |
   | Never opened | Never opened, but someone picked it, or it came with the phone | No |
   | Not used in months | Not opened for 90 days (a setting) | No |
   | Worth a look | Administers the phone, has accessibility or notification access, or did not come from a store | No |

3. **Clean.** You review the ticked apps by name and confirm. Apps you installed are uninstalled.
   Apps that came with the phone are switched off (`pm disable-user --user 0`), because Android does
   not let anyone remove them without root. Each one is then checked on the phone, so "done" means the
   phone shows it, not that adb said so.
4. **Undo.** History keeps every change. A switched-off app can be switched back on. An uninstalled
   one gets a link to its store page; what it had saved is gone.

## What it refuses

The backend refuses these, whatever the page shows. If one is on the list, nothing on the list is
touched.

- DeviceKit's own apps, the uiautomator helpers and the adb keyboards.
- The current home screen and keyboard, the default apps, the stores, core Android packages, and any
  preinstalled app without an icon that is not a known ad app.
- Apps an active extension drives (its `device_requirements.package`, or the package in its settings)
  and apps named in a saved automation.
- Apps you told it to **Keep**.
- Any app the scan did not suggest.

An app that only something *outside* DeviceKit uses, such as a script on this PC, is not known here.
Press **Keep** on it once.

## Weekly check

Off by default. When on, it scans each connected phone once a week and sends a DeviceKit notification
if a new app installed itself. It never removes anything. The first check only learns what is there.

## Adding an ad app

Add an entry to `backend/data/ad_apps.json`. `match` is a package name, or a prefix ending in `*`.
`why` is shown to the user, so say what the app does. Only add apps whose maker, or a write-up you
trust, says so.

`backend/data/known_apps.json` holds the stores, the packages that are always refused, and the apps
that extensions drive without declaring it.

## Good to know

- Android remembers app use for a limited time. The page says since when, and an app older than that
  record is described as "no use since", not "never opened".
- The phone keeps about a day of store activity. After that nobody can tell whether a Google Play app
  was picked by hand, so it is listed under Installed itself but left unticked.
- Samsung puts unused apps to sleep. Those still count as on, because a tap wakes them.
- Sizes come from the phone's own daily count, so they are approximate.
- A scan never waits for the phone's screen. Removing goes through DeviceKit's screen lock: if another
  task is using the phone, the app is reported as not removed. Try again a moment later.

## API

All under `/ext/devicekit-cleaner`. Reading needs the `devices:read` scope, changing `devices:command`.

| Call | Does |
| --- | --- |
| `GET /devices` | Phones adb can reach |
| `GET /devices/<id>/scan` | Groups, reasons, protected apps |
| `POST /devices/<id>/clean` with `{"packages": [...]}` | Removes exactly those. 409 and a `refused` list if any is protected |
| `GET /devices/<id>/history` | What was done |
| `POST /devices/<id>/history/<row>/undo` | Switches a switched-off app back on |
| `GET /keep`, `POST /keep` with `{"package", "name"}`, `DELETE /keep/<package>` | Apps to leave alone, on every phone |

Tests: `backend/tests/test_cleaner_extension.py`. They use a pretend phone that answers in the format
recorded from a Galaxy A03s on Android 13.
