# devicekit-whatsapp

Sends one WhatsApp message a day from a phone running WhatsApp Business: it reads the day's post
from a JSON feed, opens each recipient's chat with the text already in the composer, taps Send and
checks that the composer emptied. It can also post the same text to a Channel the account runs.

WhatsApp has no API for the Business app or for Channels, so this drives the app's screens, like
the ExpressVPN driver (`devicekit-vpn`). WhatsApp's terms do not allow automated sending from the
app, so keep the volume to what a person would send: a daily post to people who saved the number.

## How a send works

Version 1.5.0 checks the foreground app, exact channel header, channel-specific controls and a single visible composer before typing. A rehearsal repeats that check before clearing the draft. A destination change or duplicate matching channel row requires the operator to inspect the phone.

1. Wake the screen; refuse if a lock screen is up (the taps cannot pass a PIN).
2. Send WhatsApp to the background, then `am start` (new, cleared task) an
   `https://api.whatsapp.com/send?phone=<digits>&text=<encoded>` link aimed at the package, which
   opens the chat with the text filled in. Without the trip to the background, a dialog an earlier
   refusal left up makes the link land on WhatsApp's home screen.
3. Refuse anything but a chat composer: WhatsApp not set up, a number that is not on WhatsApp, an
   update or expiry screen.
4. Check that the composer holds the whole message, then tap Send (or, in dry run, clear it).
5. Confirm the composer emptied. If it did not, the send is **unverified**: never retried, and a
   `whatsapp.send.failed` notification goes out.

A Channel post starts WhatsApp's launcher activity in a cleared task (a plain launch resumes the
last chat, where the tab bar is hidden), taps the tab whose description is `Updates`/`Novedades`,
opens the channel by its exact name and types the message. If the channel has no row there, it
looks in `Chats`, where WhatsApp announced that Channels move around 2026-12-20. Two rows with the
name, or a chat that only shares it, are refused before anything is typed.

Driver 1.1.0 refuses to type over an existing channel draft or an unreadable
composer. A dry run checks the exact text before clearing and verifies the empty
composer afterwards. If either check fails, inspect the phone. The driver
refuses overlapping WhatsApp flows on the same phone. Keep the phone idle to
avoid interference from other apps or manual input.

After any refusal the phone goes back to its home screen. Everything before the Send tap is safe
to retry. The version ceiling (`max_app_version`) keeps the
driver off any WhatsApp build newer than the one it was checked on.

## Setup

1. On the phone: set up WhatsApp Business, turn off auto-update for it in the Play Store, keep the
   phone plugged in with no screen lock (or the taps cannot run), and connect it by USB or Wi-Fi ADB.
2. Install the extension, then set its config:
   - `feed_url` and `feed_token`: a JSON feed shaped `{"posts": [{"key", "available", "reason",
     "text"}]}` (the `{"data": {...}}` envelope is accepted too).
   - `post_key`: which post goes out each day (default `piezas`).
   - `recipients`: `Name: +58 412 1234567`, one per line or comma-separated, country code first.
   - `channel_name` and `post_to_channel` to also post to a Channel.
   - `send_time` and `timezone` (default `07:00`, `America/Caracas`), `catch_up_minutes`
     (default 120: a PC that slept through the send time still sends when it wakes).
   - `max_app_version`: the installed build, e.g. `2.26.48`.
3. Check: `GET /ext/devicekit-whatsapp/status` (device, version, ready) and `GET /preview`
   (today's text).
4. Try a dry run: `POST /ext/devicekit-whatsapp/send` with `{"to": "+58...", "dry_run": true}`
   types the message on the phone and clears it.
5. Go live: set `dry_run` off and `daily_enabled` on. The schedule ticks every 5 minutes and
   sends once a day, after the send time.

## Keep it running (Windows)

The daily send only happens while the DeviceKit backend runs. `backend/serve.py` runs it as a
background service: no console, debug and reloader off (the reloader would start a second set of
job workers), `127.0.0.1` only, output in `backend/output/logs/devicekit-service.log`, and it
exits if port 7317 already answers. Start it at login with a scheduled task:

```powershell
cd backend
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
$be = (Get-Location).Path
Register-ScheduledTask -TaskName DeviceKit `
  -Action (New-ScheduledTaskAction -Execute "$be\.venv\Scripts\pythonw.exe" -Argument "`"$be\serve.py`"" -WorkingDirectory $be) `
  -Trigger (New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME") `
  -Settings (New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -ExecutionTimeLimit 0 -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew)
Start-ScheduledTask DeviceKit
```

`Stop-ScheduledTask DeviceKit` before running the dev backend (`dev.ps1`), and
`Start-ScheduledTask DeviceKit` after. The PC must be on and logged in at the send time.

## Routes

Version 1.2.0 adds the host-only workflow step `whatsapp_check_edition`. Select
**Check Tunotica edition** from DeviceKit's template catalog and run it with
the feed configured. It reports the expected day and source day in the
publication time zone. A current feed declaring no edition skips the run.
A stale, invalid or undated Tunotica edition blocks the run before the driver
opens a channel. The channel rehearsal uses the same feed check.

| Route | What it does |
| --- | --- |
| `GET /ping` | Package and dry-run state |
| `GET /status` | Device, WhatsApp version, ceiling, ready or the reason not, today's schedule |
| `GET /preview` | Today's post from the feed (touches no device) |
| `POST /send` | `{to, text?, post_key?, channel?, dry_run?, device_id?}`: one message now |
| `POST /run-now` | Today's daily send now, outside the time window (the ledger still applies) |
| `GET /sent` | The send ledger, newest first |

Driver refusals answer 409, an unverified send 500 with `unverified: true`, a feed problem 502.

## When WhatsApp updates

An update above `max_app_version` makes every send refuse with a version-policy error. Update on
purpose: install the new build, run a dry run, and if the screens still match raise the ceiling.
If they moved, add a `VersionAdapter` for the new range in `backend/adapters.py`.
