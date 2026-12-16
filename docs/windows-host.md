# Install DeviceKit Host on Windows

Extract the whole distribution folder and double-click **DeviceKit.exe**. The launcher shows progress during longer starts and closes when the dashboard opens. Use **DeviceKit.cmd** for terminal commands or for a distribution without the bundled interpreter. DeviceKit installs under your Windows account, starts the dashboard at `http://127.0.0.1:7320` and opens the receipt from its first worker check. Later launches open the dashboard. Find the receipt again under **Automations → Runs** or with `DeviceKit.cmd doctor`. A distribution built with the interpreter and wheels runs offline. A smaller distribution requires Windows Python 3.11 and either a wheelhouse or access to the Python package index.

The host stores its database, account keys, installed extensions and logs under `%LOCALAPPDATA%\DeviceKitHost`. The dashboard and API listen on loopback. For a second computer, use the scoped client and separate HTTPS template gateway. [Remote template setup](remote-templates.md)

## Operate the installed host

Run these commands from PowerShell in the installed folder.

```powershell
.\DeviceKit.cmd status
.\DeviceKit.cmd first-run
.\DeviceKit.cmd stop
.\DeviceKit.cmd start
.\DeviceKit.cmd open
.\DeviceKit.cmd diagnostics
.\DeviceKit.cmd doctor
.\DeviceKit.cmd doctor --device SERIAL
```

**Diagnostics** prints the version, release fingerprint, database revision, worker readiness and row counts. The private host log is under `data\host.log`. For automatic startup at Windows sign-in, run `.\DeviceKit.cmd autostart --mode on`. Use `--mode status` to inspect it or `--mode off` to remove this installation's task.

**Doctor** lists the local ADB transports, their authorization state and paired installations in the default workspace. Select one device to inspect its Android user, screen lock, available storage, clock offset, Reader and agent versions, and the active named Reader profile. An administrator can use **Automations → Phone tasks → Connection setup** in a selected workspace for the same phone checks. Use the existing pairing again after correcting a time difference.

To choose another directory or a free port on first install, run `.\DeviceKit.cmd install --home C:\DeviceKitTrial --port 7321`. Use the launcher inside that directory for subsequent operations.

## Pair an Android device over USB

1. Enable USB debugging on the phone, connect it and accept Android's authorization prompt. DeviceKit uses the host's Android SDK Platform-Tools when available. The Windows distribution also includes ADB in its private Python environment.
2. From the installed directory, run `.\DeviceKit.cmd doctor` to see the connected serial. The Windows download includes ADB and the UIAutomator2 dependency with its internal Android helper. It omits the DeviceKit Agent and sample Reader APKs. With a compatible full DeviceKit Agent installed, open its USB pairing screen and run `.\DeviceKit.cmd pair --device SERIAL`. Only use `--install-agent` with a custom distribution that includes the agent APK.
3. On the phone, tap **Show pairing code**. Enter that code in the console on the connected computer. The phone stores its enrollment key and sends a signed heartbeat. The command closes the temporary USB tunnel after confirmation.
4. Run `.\DeviceKit.cmd pair --device SERIAL` again and tap **Check connection** to verify the stored key. Pairing does not enable an accessibility service. For a Reader workflow, install the owned Reader sample and select the phone in **Automations → Phone tasks**. [Reader setup and verification](phone-tasks.md)

## Use a local template repository

Keep data-only releases in files named `NAME-rNUMBER.devicekit.json`. The extracted launcher can check the directory without installing a host or connecting a phone. To check a change against an earlier checkout, pass its package directory with `--baseline`. Use `--dependencies DIRECTORY` when a child release comes from another source. The check compares canonical package hashes and follows each child to its exact release, including nested children.

```powershell
.\DeviceKit.cmd templates check C:\Projects\devicekit-templates\packages
.\DeviceKit.cmd templates check C:\Projects\devicekit-templates\packages --baseline C:\Projects\previous\packages
```

Then review the packages against the installed host's actions and sync the reviewed releases. Supply the same workspace UUID on both commands when syncing to a private workspace.

```powershell
.\DeviceKit.cmd templates review my-templates C:\Projects\devicekit-templates\packages
.\DeviceKit.cmd templates sync my-templates C:\Projects\devicekit-templates\packages --fingerprint REVIEWED_FINGERPRINT
```

The host copies the package JSON into its database. Each release number identifies immutable content. Older releases stay available when you remove files from the checkout. The dashboard shows unavailable driver versions and verifies the installed driver and sample cases when you import a release.

## Use a second PC

From the installed host folder, initialize the separate template gateway with this computer's private LAN address. The packaged dashboard uses 7320 by default and the gateway uses 7321. The `init` command also accepts `--port`. For a test on one computer, use `127.0.0.1` for both addresses.

```powershell
.\DeviceKit.cmd remote init 192.168.1.10
.\DeviceKit.cmd remote approve worker-check worker-check --device worker-check
```

For another Windows PC, run `.\DeviceKit.cmd remote kit --windows` on the host. The command prints a ZIP path and SHA-256. Transfer that ZIP through a trusted channel, extract it on the client PC, and open **DeviceKitClient.cmd** to display the local IP and pairing hash. This kit includes its own Python runtime. For a computer with Python 3.10 or newer, the smaller `data\template-gateway\DeviceKit-client.zip` provides `py devicekit_remote.py pair`. Use the client’s displayed private IP and pairing hash in the host commands below.

```powershell
.\DeviceKit.cmd remote grant other-pc 192.168.1.11 PAIRING_HASH worker-check --expires-in-hours 24
.\DeviceKit.cmd remote start
.\DeviceKit.cmd remote status
```

On the Windows client, run `.\DeviceKitClient.cmd doctor`, `.\DeviceKitClient.cmd list` and `.\DeviceKitClient.cmd run worker-check`. Doctor reports the selected local route and whether the gateway certificate verifies. The same commands work after `py devicekit_remote.py` in the smaller kit. The client waits for the result. Reusing the request ID retrieves the original run after a lost response. Stop the listener with `.\DeviceKit.cmd remote stop` or revoke that PC with `.\DeviceKit.cmd remote revoke other-pc`. Stopping or upgrading the packaged host closes the gateway. Start it explicitly after a restart. [Available templates and Tunotica setup](remote-templates.md)

## Update or roll back

Get a trusted distribution and compare its archive SHA-256 with the release checksum supplied by the publisher. Keep the distribution launcher with the matching archive.

```powershell
.\DeviceKit.cmd check-update --bundle C:\Releases\DeviceKitHost.zip --sha256 EXPECTED_SHA256
.\DeviceKit.cmd upgrade --bundle C:\Releases\DeviceKitHost.zip --sha256 EXPECTED_SHA256
.\DeviceKit.cmd rollback
```

An update installs dependencies before stopping the current worker. The host then drains its work, retains a checked backup in `data\upgrade-backups`, rehearses the migration on a restored copy and starts the selected release from a new data directory. A rollback rehearses the previous release against a copy of the current database. It preserves later workflows, run receipts, pairing keys and settings. For drivers present in both releases it restores the earlier extracted build. If the previous release cannot read the current schema, the switch stops and the current installation stays selected.

In **Extensions → Installed**, a replacement driver shows its pending version until the host restarts. Its current version continues serving workflows in the meantime. Use **Cancel change** before restarting or select a retained build to restore it on the following restart. A driver first installed with an older version of DeviceKit may lack a retained archive.

The packaged launcher tests staged drivers against a private copy before starting them. Open **Extensions → Installed** after a failed verification to see which build was deferred. The previous build can continue serving. A reviewed deferred build can be scheduled again.

### Check Tunotica from the client

Install the bundled WhatsApp driver from **Extensions** and configure its feed and publication time zone. The edition check can run on the host. New channel rehearsal grants require driver 1.5.0 or later. Configure the exact channel name and its designated phone. The driver checks the visible channel title and composer before typing and again before clearing the draft.

```powershell
.\DeviceKit.cmd remote approve edition tunotica-edition-check
.\DeviceKit.cmd remote approve channel-dry tunotica-channel-dry-run
.\DeviceKit.cmd remote grant other-pc CLIENT_PRIVATE_IP PAIRING_HASH edition channel-dry --expires-in-hours 8
.\DeviceKit.cmd remote start
```

In PowerShell on the other Windows PC, start with the edition check. The client waits for the result and prints a run ID.

```powershell
.\DeviceKitClient.cmd doctor
.\DeviceKitClient.cmd run edition
.\DeviceKitClient.cmd run channel-dry
.\DeviceKitClient.cmd result RUN_ID
```

The edition check compares the feed’s date with the expected publication date. The channel rehearsal uses its own assigned phone and channel. An unavailable, stale or undated edition stops before the composer opens. A successful rehearsal types the draft, clears it and verifies the cleared composer. If the connection drops after submission, repeat the request with the same request ID or read its receipt by run ID. Review the grant again after changing the driver configuration. In the smaller Python client kit, use `py devicekit_remote.py` in place of `.\DeviceKitClient.cmd`.
## Grant an installed package

Install a versioned package in **Phone tasks**. For phone checks, assign the installation to its phone and Android profile first. Run the following in the installed host directory, using the workflow ID from the saved installation. Add `--workspace WORKSPACE_UUID` to both package commands for a workspace installation.

```powershell
.\DeviceKit.cmd remote review-package WORKFLOW_UUID
.\DeviceKit.cmd remote approve-package reader-check WORKFLOW_UUID REVIEW_FINGERPRINT
.\DeviceKit.cmd remote grant other-pc CLIENT_PRIVATE_IP PAIRING_HASH reader-check --expires-in-hours 8
.\DeviceKit.cmd remote start
```

The review lists every action, decision path, child release and execution limit. Phone checks also pin the hardware, Android user and relevant app versions. Supported package actions include short waits, phone health reports, shared screen checks and Reader saved or read checks. The worker rechecks the approved package and phone before each action.

When the review shows `reconnect: same_phone_and_profile`, a fresh request can use the same phone after USB reconnects. DeviceKit checks the hardware identity, Android profile and app version again. A connection change during an active run stops it. Earlier grants retain their original connection requirement until you review and grant the package again.

For a phone-bound Tunotica rehearsal, install **tunotica-channel** release 4 with the bundled WhatsApp driver 1.5.0. Choose the channel on the local installation, run its phone readiness check and assign the Android profile. Use the two package commands above with that workflow ID and a name such as `daily-dry`. Review the exact destination and app version before granting the name to a PC. Running `DeviceKitClient.cmd run daily-dry` types and clears the current edition. The receipt reports `dry_run_completed` after DeviceKit verifies the empty composer. A changed destination, app, driver or local feed setting requires a new review.

The client command `py devicekit_remote.py run reader-check` returns `reader_item_saved` when a single Reader check confirms the item with zero Save taps. Local run history holds the detailed evidence. A changed package, child action, phone binding or app version requires a fresh local review.

## Build a distribution from source

Compile the dashboard in `frontend` with `npm ci` and `npm run build`. Build the full agent APK if the distribution will offer USB installation. Prepare the Windows wheels with the same Python architecture as the supplied runtime.

```powershell
python -m pip wheel -r backend\requirements.txt --wheel-dir build\host-wheels
python scripts\build_host.py --output dist\DeviceKitHost --zip --dashboard frontend\dist --wheelhouse build\host-wheels --runtime C:\Python311
```

Install the .NET SDK on the Windows build machine to compile the GUI launcher. Use a trusted, clean Windows CPython 3.11 distribution with its license. The builder includes its standard library and project wheels. Build into a new directory for each release. Pass `--zip` to also create a single downloadable ZIP and its sibling `.zip.sha256` file. Check this outer checksum before extracting and opening `DeviceKit.exe`. The inner `DeviceKitHost.zip` contains a manifest with the SHA-256 of each packaged file. The builder excludes installed drivers, checkout credentials, private databases and run evidence. Keep private test results outside the distribution.
With `--zip` the builder also produces `DeviceKitHost.zip` and `DeviceKitHost.zip.sha256` **beside** the distribution folder. Compare `Get-FileHash -Algorithm SHA256 .\DeviceKitHost.zip` with the published checksum before extracting the download.

## Check Reader through the paired agent

After pairing a full DeviceKit agent, use **Phone Tasks → Paired installations** to link its Android user. In an assigned Reader workflow, inspect and name the active Reader profile. Install Reader 5 or 6 and the matching full agent from the same release. The Reader provider requires Android 12 or later and both APKs must use the same signing key.

From the installed host folder, use the linked installation ID shown in Phone Tasks. Choose the host’s private IPv4 address reachable from the phone. The dedicated listener closes at the end of the session. The dashboard stays on loopback.

```powershell
.\DeviceKit.cmd reader-session start LINK_ID --host PRIVATE_HOST_IP --minutes 15
.\DeviceKit.cmd reader-session status
.\DeviceKit.cmd reader-session stop
```

Tap **Allow Reader checks** on the phone. Import the **Reader agent status** template and bind its installation, named profile, item and required state. Once the phone connects over private HTTPS, a workflow can check a saved or read flag with USB unplugged. Each run requests a fresh answer. Locking the phone, switching the Reader profile, revoking enrollment or ending the session prevents confirmation. For workspace-owned links pass `--workspace WORKSPACE_UUID`. On a disposable emulator, `--host 127.0.0.1 --emulator` uses the Android emulator’s host alias.
