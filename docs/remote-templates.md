# DeviceKit automation templates

## Use templates on one PC

Open **Automations → Templates**. Choose a workflow, fill in any fields and
review the steps. **Add to Automations** saves an editable manual copy in the
active workspace. Select **Run locally**, then **Execute**. The result screen
follows the queue until the run finishes. No pairing or network setup is needed.

| Template | Requirements |
| --- | --- |
| DeviceKit worker check | Just the backend and its job worker. No phone is needed. |
| Tunotica channel dry run | Active WhatsApp Business extension, feed and channel configuration, and an idle phone administering that channel. |
| Device capability check | An agent that reports capabilities. Enter the capability to check. |
| Screen text check | A device showing the screen you want to check. Configure the wait and expected text. The graph is editable. |

The bundled definitions live in the backend package. Identical settings reuse
the matching copy. Changing settings creates another copy and preserves
existing edits. Human-readable tags record the template name and version.
Templates never grant remote access or enable automatic triggers. For
imported JSON graphs, replace cron, event or webhook nodes with a manual
trigger first. Add them in the workflow editor and activate the saved draft
under **Review triggers**. [Phone tasks](phone-tasks.md) manages private
templates and shared checks. The packaged Windows launcher also offers a local review for eligible versioned packages.

On the dashboard API, `GET /automations/templates` lists the catalog.
`POST /automations/templates/{slug}/preview` accepts an `inputs` object.
`POST /automations/templates/{slug}/install` takes the same inputs and
the preview's `fingerprint`. A stale fingerprint or missing prerequisite
returns 409. Listing requires `automations:read`. Setup requires
`automations:write`. These routes also appear under `/api/v1`.

To share an eligible installed copy later, open **Optional host approval**.
The displayed `approve-installed` command checks the exact saved definition
on the host. For an installed data-only package, use the Windows launcher's
`remote review-package` command to inspect its actions, branch paths,
child versions, limits and phone binding together. The listener and client grants are separate steps.
See [Windows host setup](windows-host.md#grant-an-installed-package).

## Optional access from another PC

The host keeps the phone, feed credential and job worker. A self-contained Windows host release can export a client kit with its own interpreter using `DeviceKit.cmd remote kit --windows`. The smaller public client kit uses Python 3.10 or newer. For a source checkout, port **7320** serves three
HTTPS routes. The dashboard, ADB, extension endpoints and webhooks stay on
the main service at **127.0.0.1:7317**. Leave that port private even when
scoped dashboard keys exist. Solo mode can still admit requests without a key.

## Prepare the host once

Run PowerShell from the repository root as the user running DeviceKit. Use the
same database configuration as the main service. Start the regular backend
with `backend/serve.py` if it is not already running. The template listener
does not start another worker, scheduler or dashboard.

Replace the example IP with the Ethernet or Wi-Fi IPv4 address of the host.
For the Tunotica template, configure the bundled WhatsApp extension with a
feed, a fixed phone serial and a channel first.

```powershell
$py = ".\backend\.venv\Scripts\python.exe"
$admin = ".\backend\template_host.py"
& $py $admin init 192.168.1.10
& $py $admin approve tunotica-channel-dry-run .\examples\automations\tunotica-channel-dry-run.json
& $py $admin approve worker-check .\examples\automations\worker-check.json --device worker-check
```

`init` refuses to overwrite an existing host. It writes the host private key,
certificate, policy and public ZIP under `%LOCALAPPDATA%\.devicekit-template-host`.
Keep this directory private. Only **DeviceKit-client.zip** travels to the
second PC. Use a trusted transfer method since the ZIP contains executable
Python and the certificate the client trusts. It contains no passwords.

## Pair the second PC

Extract the ZIP and open PowerShell in the extracted folder.

```powershell
py devicekit_remote.py pair
```

Give the host operator the printed local IP and pairing hash over a trusted
channel. On Windows, the client stores the credential under
`%LOCALAPPDATA%\.devicekit-remote`, encrypted for the Windows user who paired
this PC and bound to the host identity. An updated kit upgrades an existing
plaintext pairing file on its next use and preserves the host grant. On Linux
and macOS use `python3`. The client stores a private key file in
`~/.devicekit-remote`. Keep the client credential directory private.
[Windows Data Protection API](https://learn.microsoft.com/en-us/windows/win32/api/dpapi/nf-dpapi-cryptprotectdata)

Use an updated client kit for each copy on the same Windows account. Before
sending a credential, the client checks the actual connection's source address
and compares the host certificate with the exact certificate in the kit.

Pairing does a route lookup without sending a request. The address should
belong to the other PC's LAN adapter. If a VPN sends local traffic through
its tunnel, allow access to the trusted local network in the VPN settings,
then run `pair` again. Never grant an internet or public VPN address, forward
a router port or disable the firewall. Reserve both PCs' LAN IPs if possible.

## Allow the client and start HTTPS

On the host, substitute the actual client IP and hash. Grant only the named
templates you want this client to use. Repeating `grant` replaces its list.

```powershell
$pcIp = "192.168.1.11"
$hash = Read-Host "Pairing hash printed on the other PC"
& $py $admin grant second-pc $pcIp $hash worker-check tunotica-channel-dry-run
& $py $admin serve
```

Leave this terminal running. Ctrl+C stops the listener. The service refuses to
listen without a grant. Changes to grants apply on the next request.

Add `--expires-in-hours 8` to the grant command for an eight-hour window. Changing a client's permitted templates preserves its existing expiry unless you supply a new lifetime. The worker rechecks the grant, host driver and destination before using the phone. Queued submissions expire after 15 minutes.

If the firewall blocks port 7320, have an administrator permit inbound TCP
only from that client IP to the host IP on that interface. The following
example is for a trusted Ethernet network with Windows profile `Private`.
Check the profile with `Get-NetConnectionProfile`. If it says `Public`, verify
the network is trusted with the administrator before creating a rule for the
actual interface and profile. Decline blanket Windows access prompts for Python.

```powershell
New-NetFirewallRule -Name DeviceKitTemplates -DisplayName "DeviceKit templates" `
  -Direction Inbound -Action Allow -Protocol TCP -LocalPort 7320 `
  -LocalAddress 192.168.1.10 -RemoteAddress 192.168.1.11 `
  -InterfaceAlias Ethernet -Profile Private -EdgeTraversalPolicy Block
```

The API independently checks the peer IP and credential. It ignores proxy
headers. If a client address changes, update both the grant and firewall rule.

Port 7318 belongs to the dashboard. If an older kit points there, run
`& $py $admin kit` and transfer the refreshed ZIP. Retire any old template
firewall rule for 7318. The refresh preserves the host certificate and grants.

## Run and check the result

On the second PC, run the queue check first. It takes no action on the phone.
The rehearsal forces dry-run mode for that request. An enabled daily schedule
can publish separately when the extension’s global dry-run switch is off.
For a rehearsal, use an idle, unlocked phone. Save any draft in the channel.
WhatsApp driver 1.1.0 refuses a nonempty channel composer and verifies
clearing without tapping Send. Older installations can replace drafts and
do not verify clearing. Check the installed version before running.
The gateway refuses new channel runs during the daily send window and five
minutes either side. Keep the phone free of competing actions until completion.

```powershell
py devicekit_remote.py list
py devicekit_remote.py run worker-check
py devicekit_remote.py run tunotica-channel-dry-run
```

The client prints a request ID before submission and a run ID on acceptance.
It polls for up to three minutes. Use `--no-wait` to return immediately.

| Result | Meaning |
| --- | --- |
| `completed` | The approved checks finished. |
| `dry_run_completed` | The channel rehearsal finished. A current grant also returns `draft_cleared: true` and `sent: false` after the worker confirms its temporary-draft receipt. |
| `post_unavailable` | The feed has no available post. No message was typed. |
| `stale_edition` | The edition or its feed is from a different publication day. Check the source on the host. |
| `undated_edition` or `invalid_edition` | The source cannot establish freshness. Inspect its timestamps and availability flag. |
| `admission_paused` | A host administrator paused new work. Start a fresh run after the host resumes. |
| `approval_changed` or `request_expired` | The grant, approved host configuration or request lifetime changed before execution. Review access on the host. |
| `phone_locked` | Unlock the phone locally before planning another run. |
| `check_draft` | Inspect the channel composer locally. An existing draft was preserved or the worker could not verify clearing. When a write is uncertain, `needs_review: true` directs the host operator to Run reviews. |
| `check_channel` | Inspect the channel shown on the phone. Its title, channel controls or matching row could not be verified. |
| `interrupted` or `check_host` | Inspect the run in DeviceKit on the host. |

If the connection drops, look up the run or repeat the POST with the **same**
request ID. A fresh ID starts a new rehearsal. Reusing a key after a failed
run returns that failure. Review it before requesting any new run.

Driver 1.2.0 checks the configured publication time zone before requesting the
screen. A dated non-publishing day finishes as `skipped`. An invalid or stale
edition finishes as `blocked`. The host also offers **Check Tunotica edition**
in Automations → Templates. Install it to inspect freshness with the phone
disconnected. The edition check is a local template. The remote grant continues
to identify the approved channel rehearsal.

```powershell
py devicekit_remote.py result RUN_UUID
py devicekit_remote.py run tunotica-channel-dry-run --request-id REQUEST_UUID
```

## API and templates

Use the bundled certificate to verify HTTPS and the client credential in an
`Authorization: Bearer …` header. No query string, body, browser origin or
caller-controlled arguments are accepted.

| Route | Response |
| --- | --- |
| `GET /v1/templates` | Names granted to this client |
| `POST /v1/templates/{name}/runs` | Requires a UUID in `Idempotency-Key`. Returns 202 for new work or 200 for a replay |
| `GET /v1/runs/{run_id}` | Status, safe result code, step counts and times for this client's run |

Run creation and job publication commit together. Retries deduplicate while
the run record and client identity exist. The listener throttles new runs on
each device to one per 15 seconds and rejects work while an automation on
that device is queued or running. A 409 indicates a reused ID for a different
approval, 429 a busy device or schedule, and 503 a host or binding problem.
Raw errors, screenshots, message text and phone identifiers stay on the host.

For another template, review the JSON locally, then use `approve NAME FILE
--device SERIAL` and update the client grant. Approval copies the steps.
Editing the source file can't change an existing approval. The first version
accepts up to 16 linear steps with these configurations.

| Step | Required configuration |
| --- | --- |
| `wait` | `delay` in milliseconds, 1–5000 |
| `assert_element` | `by` (`text` or `resource_id`) and `value` |
| `require_capability` | `capability` |
| `whatsapp_post_channel` | Literal `post_key` and `dry_run` set to `"yes"` |

Graphs, live sends and arbitrary extension code cannot be submitted remotely.
WhatsApp approvals check the configured feed, destination, package and
extension checksum at submission. Changes require local review and a new
approval. The host, its administrators and installed extension code remain
trusted. Avoid editing settings while work is queued.

## Revoke or rotate

Host administrators can open **Automations → Phone tasks → Remote access** to review client scopes, shorten an expiry or revoke a grant. Access history includes the latest 200 CLI and dashboard changes. With a custom CLI `--dir`, set `DEVICEKIT_TEMPLATE_HOST_DIR` on the dashboard host to the same directory.

Run `revoke second-pc` through the host CLI to deny further requests. Run
`remove NAME` to withdraw a template from every client. A worker rechecks access at pickup and before a device step. An action already in progress can finish. A new approval or client identity cannot read old results.
For a lost credential, revoke first, then pair with a fresh key on a trusted
PC. Remove the Windows rule with `Remove-NetFirewallRule -Name DeviceKitTemplates`
when retiring the listener.

After a host IP change or before certificate expiry (one year), stop the
listener and move its private directory to secure storage. Initialize again,
review approvals and pair clients using the new kit. Check pending runs
locally before switching identities. Never bypass TLS certificate checks.
