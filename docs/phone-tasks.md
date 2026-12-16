# Phone tasks

Open **Automations → Phone tasks** on the host. The private library lives in the active workspace. The separate **Templates** button lists the bundled workflows, including Tunotica. Neither library opens a network port.

## Try a layout change without a phone

1. Open **Record or repair**. Name the check **Item saved**. Keep **Reader · original layout** and click **Load sample screen**.
2. Select the ID ending in `/saved`. Click **Preview check**. Review the saved IDs and counts, then **Save check and workflow**. This creates a shared check, a versioned private template and a manual workflow.
3. Click **Test this workflow**. Choose **Reader · changed layout** and **Replay checks**. The result is **Missing element**.
4. Under **Record or repair**, choose **Item saved** and the changed layout. Load it, select `/saved_marker` and click **Test repair**. Review both layout results and the list of affected workflows. Click **Use this version**.
5. Replay **All recorded layouts**. Both should say **Verified**. Try the duplicate and sign-in screens. They should report **Ambiguous match** and **Missing element**.
6. To reverse the repair, select v1 and **Review version switch**. The preview shows which layouts will lose coverage. Applying it affects future runs. Previously queued runs retain their version.

The reader is a collection of example screens. Offline replay evaluates only lists of shared checks. It never invokes device or extension executors. **Run** on the Automations page executes the actual saved workflow.

If a marker disappears, **Record or repair** can suggest replacement resource IDs. It looks for a unique ID with matching name words and another recognizable resource on the screen. Each suggestion must pass the saved layouts and preserve every rejected example. Select a suggestion to inspect it, then use **Test repair** to review the change and affected workflows.

For a list that repeats a control on every row, load the screen and use **Look inside an item container**. Choose a resource ID that identifies that item across reordering. Then select the marker inside it. Try **Reader · two books on a shelf** with `field_notes_row` and `row_saved`. The reversed shelf passes and **Reader · other book saved** fails. A missing or duplicated item container blocks the match. A transferred check carries the reviewed resource IDs and counts.

## Save an item in DeviceKit Reader

In **Automations → Templates**, choose **Save Reader item**. Select `field-notes` or `reading-list`, add the template to Automations and run it on a phone with the Reader sample installed. Run Detail shows the item ID, the state before and after, and the number of save taps. Closing Reader between runs preserves the item.

To install Reader on another Android phone, build the APK from the repository root using the Android SDK and the project's Gradle wrapper. Replace `SERIAL` with the authorized phone's ADB serial.

```powershell
Push-Location agent-android
.\gradlew.bat :sample-reader:assembleDebug
Pop-Location
adb -s SERIAL install -r agent-android/sample-reader/build/outputs/apk/debug/sample-reader-debug.apk
```

The **Save Reader item** step is also available in the list and graph editors. A private template created from this step lets each installation choose its own item.

Reader 4 also tracks whether each profile has read an item. **Mark Reader item as read** and **Check Reader item is read** use the same verified-action SDK as Save. A rehearsal reports whether a change would be necessary. Run Detail records the item, initial and final state, app version and tap count. Switching profiles keeps the two profiles' state independent.

The public Windows download omits the DeviceKit Agent and sample Reader APKs. A custom distribution built with `--reader-apk` can install the sample with `DeviceKit.cmd install-reader --device SERIAL`. Android must authorize the selected device. The host reserves its screen, verifies its foreground Android user and reports the installed version. Android shares an updated app binary across users of the same device.

To rebuild the six compatibility fixtures, run `.\scripts\build_reader_versions.ps1` in the repository root. The APKs are under `agent-android/sample-reader/build/compat`. Version 1 uses the original Save button. Version 2 changes its identifier. Version 3 adds account binding. Version 4 adds the read state. Version 5 lets the paired agent confirm item state. Version 6 adds opt-in reminder collection.

### Rehearse on a phone

To check one saved action, open **Run → Run scope**, select **Test step** and choose **Preview rehearsal**. Review the action and its phone before starting. Run Detail records the original step and the result. Steps that read earlier outputs, branch or pause for approval need a whole-workflow rehearsal. A single-step test uses the same saved account, phone, action revision and rehearsal handler as the workflow.

On a phone’s live view, choose **Record** and click an enabled app control. DeviceKit reads the control before dispatching the tap and saves its Android resource ID and app version. If it cannot distinguish the control, choose a different one or explicitly select **Record next tap as coordinates**. Finishing opens an inactive draft. A rehearsal checks the recorded control without tapping it. A new app version requires a fresh review. Duplicate controls block a tap before dispatch.

To reuse a recorded Android control on another host, choose **Save as template**, then **Transfer templates → Export package**. Format 8 carries the resource ID and exact app version code. Import shows the controls that a live run can tap. Choose the local phone and rehearse the installed copy first. A covered, disabled or ambiguous control blocks replay. An acknowledged tap records the Android input. Add a separate check for the app state that should follow.

Open the workflow's **Run** dialog, select its phone and choose **Preview rehearsal**. Review what each installed action can do. **Start rehearsal** queues that plan on the worker and uses the same phone reservation as a live run. Reader opens the requested item, reports its observed state and whether it would tap Save, and leaves its saved state intact. With WhatsApp driver 1.5.0, the channel rehearsal types and clears a temporary draft on the reviewed channel. An existing draft blocks the rehearsal. If the channel changes before cleanup, open the run for review. A workflow must have a rehearsal handler for every action, including actions in child workflows.

### Repair the Reader button after an app update

Reader 1.0 uses the **Save item** button. Reader 2.0 displays **Bookmark item** with a different Android resource ID. The shared action starts with the 1.0 selector in a new workspace.

1. Open an unsaved item on the phone. In **Automations → Phone tasks → Repair Reader action**, choose the phone and click **Inspect save button**.
2. Check the item, the new button ID and the affected workflow IDs. Click **Apply shared repair** once. DeviceKit reads the screen again before accepting the repair and retains the earlier selector.
3. Run each affected workflow from Automations. Run Detail reports the shared action revision, initial and final state, and save taps. Runs already queued keep their original selector revision.

## Use personal Android phones

1. Connect and unlock a phone with Android UI Automator access. Manually open the screen you expect to see.
2. In **Record or repair**, select that phone and **Read phone screen**. Choose an ID specific to the desired state. Avoid controls such as a toolbar that appear on unrelated screens.
3. Preview and save. DeviceKit reads the screen again on confirmation. It stores the package, resource names and counts. Check the preview for private information. Device serials are local bindings.
4. Under **Install or update**, choose the template, **Install a new copy**, and another phone. Review and install. Put the second phone on its corresponding screen. Run the workflow from Automations and inspect Run Detail.
5. If the check fails, open **Review shared check** from a failed linear run. Select the second phone, read its screen and test an alternate ID. Both saved layouts must pass before a new version can be used. Queued runs keep their selected version.

The check requires exactly one match across the selected IDs in the foreground app. A different screen with the same ID may pass. Add required landmarks or a separate account check when the workflow depends on the screen or profile. Apps without usable resource IDs need an app-specific adapter.

## Reuse workflows and update one copy

### Assign a phone and check screen ownership

Open **Automations → Phone tasks → Assign a phone**. Choose a saved workflow, select a phone or automatic selection, then click **Check phone readiness**. The check reads the current Android user, its stable user serial, foreground user, display and lock state, available storage, and enabled versions of Reader and apps named by literal **Open app** steps. Automatic selection groups USB and Wi-Fi connections by physical identity. Choose a specific phone when several qualify.

Give the binding a recognizable name and click **Save assignment**. Manual runs can omit the device ID. Schedules, events and webhooks use the same binding. A worker checks the binding again while it owns the screen. A locked screen, a different foreground user or a replaced Android user blocks new actions. Losing readiness after a possible write opens the run for review. Existing phone-only assignments gain profile checks when you review and save them. An Android user can contain several app accounts. Each integration needs separate evidence of which account is signed in.

DeviceKit Reader v3 has two local profiles. Personal keeps the items saved in Reader v1 and v2. After saving a phone and Android profile assignment, open Reader and select the intended profile. Under **Assign a phone → Reader account**, enter a local name, choose **Inspect Reader account**, then **Bind this account**. Use the same name on another workflow to match the same account. A signed-out app, changed profile or unavailable account check stops a bound save. The owned Reader app also checks the account proof at the save button. Removing a binding permits future runs to use either profile.

**Phone tasks → Run limits** controls elapsed time, dispatched step attempts, retries per node, loop items, device branches and AI repair requests. Time starts at submission and includes time spent waiting for a worker or screen. Workers running branches share the initiating workflow's counters. **Run detail → Run limits and usage** shows the deadline and the amounts consumed. A new setting takes effect on future submissions. An in-flight driver call can finish after the deadline. DeviceKit checks again when it returns and flags an unconfirmed phone write for review.

For a step-list workflow, **Run → Suggest selector repairs** can propose a visible Android resource for a failed tap, wait or assertion. A local name match needs no model. The run stops and releases its screen. In **Run Detail**, inspect the old and proposed selector, choose **Apply to draft**, then **Preview repaired step**. The rehearsal checks for one match on the observed app version. Activate a reviewed draft separately to change scheduled runs.

Optional model suggestions require positive repair token and estimated spending allowances. The default spending allowance is zero. DeviceKit sends the missing resource ID and the list of unique visible resource IDs. It reserves estimated input and bounded output before dispatch, then records available token counts and the driver's cost estimate. Unknown pricing blocks a request. Missing usage keeps the reservation. Estimates can differ from provider billing. The receipt shows both the amounts reserved and the usage reported.

DeviceKit reserves the screen at the first device step and keeps it across steps on that phone. A graph switching devices releases its previous screen. Fan-out releases the parent's screen before dispatching children. **Run Detail** shows which run a waiting worker is behind. Workers wait for up to two minutes. Cancellation, completion and failure release the reservation. Single-host startup reconciles interrupted runs and clears their abandoned screen reservations.

Workers check the connection before and after device steps. If an assigned phone goes offline, its hardware identity changes, or ADB reconnects during a run, the worker stops at the next check. Dashboard tap, press, swipe, reboot and ADB commands return HTTP 409 while another operation owns the screen. SDK app-driver flows hold the reservation across their adapter steps. SDK device-control writes and gated AI writes also acquire it. Touching the physical phone still changes its screen independently.

Open **Phone tasks → Screen activity** to see who holds a screen, when a waiting run started waiting, and when its two-minute wait expires. Select a run to open its history. A held screen stays reserved until release or host recovery.

A host administrator can enter a reason and choose **Pause new work**. This covers every workspace, new submissions to the template listener, workers that have yet to start, and new screen reservations. Current screen owners can finish. **Resume new work** allows fresh requests. A previously queued run that missed its chance to start stays blocked in history, even if the host resumed before the worker picked it up.

### Find the action that needs repair

Open **Phone tasks → Action results**. Choose live or rehearsal to compare Reader saves and shared screen checks by physical phone, app version code and action revision. The view shows up to 2,000 measured attempts from the last 30 days. A checked result, a failed check and an unconfirmed write have separate counts. An interrupted worker that left an open observation contributes an unconfirmed outcome once its run ends.

Filter by phone, version or action. **Latest run** opens its trace. **Review action** opens the shared check or Reader repair screen. Offline sample replays never contribute phone observations. Measurement begins with the action-history schema upgrade.

### Schedule a workflow in local time

In the graph editor, add a **Cron Trigger**. Enter a five-field expression and an IANA time zone. For example, `30 8 * * *` with `America/New_York` starts at 08:30 local time across daylight-saving changes. You can restrict weekdays, exclude individual local dates and set quiet hours across midnight. A missing local time is skipped. A repeated local time occurs once, at its earlier UTC instant.

Open **Review triggers → Compare draft and active** to see the next five permitted starts and their UTC offsets. Choose **Activate this draft** to enable the reviewed schedule. Existing schedules continue using their saved clock until republished. An empty maximum start delay allows a late start. Set a limit to skip a run that sat too long in the scheduler or worker queue. Choose **Skip this occurrence** to record a skip while another run of this workflow is queued or running. The run history records the planned time and the reason for each skip.

### Review an uncertain result

Open **Automations → Run reviews** and select a run. Reader records its intent immediately before a save tap and confirms the effect after it reads the saved marker. A lost click response ends the run and opens a review even when the connection stays online. Check the item or destination, select the observed outcome and enter your evidence. **Record observation** stores the decision, reviewer and time against that run. The original worker result remains in history. Recording an observation submits no work to the phone.

The **Reviewed** filter lists past decisions. Review ownership survives deletion of the originating workflow. Old runs whose workspace cannot be established from an earlier database remain unavailable through the workspace inbox.

### Collect a feed without a phone

Open **Phone tasks → Feed connections**. A local administrator can select a public HTTPS endpoint for RSS 2.0, Atom or JSON Feed. Set the minimum polling interval and, optionally, a maximum age for items. A private feed can use an existing bearer credential from the same workspace's vault. The source URL must have a public hostname, port 443 and no query or embedded credential. The worker verifies TLS and reads only that origin.

Select the source and choose **Create collection workflow**. Rehearsal fetches the document and reports how many new items it would collect. A live run adds them to the connection's inbox. Both respect the minimum interval. DeviceKit recognizes an item by its feed ID or link and retains it across restarts. The item limit is 200 per document and the document limit is 512 KiB. A maximum age requires a dated item.

Each installation of the feed collection package selects its own local connection. The package contains no URL or vault identifier. Disabling a connection blocks queued polls. After enabling it again, review an installed copy's binding to use the new revision. [Feed inbox package](../examples/template-packages/feed-inbox-r1.devicekit.json)

For a reading digest, import **Collect new items and prepare a digest**. Select one local connection at installation. When the poll adds an item, the workflow saves the latest 20 articles collected from that connection in the last 24 hours. A poll with no new items skips the digest step. Open the digest from run history or under **Feed connections → Recent digests**. Each saved digest keeps its original articles and order as the inbox changes. Rehearsal reports counts and leaves both the inbox and the digest history untouched. [Feed digest package](../examples/template-packages/feed-digest-r1.devicekit.json)

### Request an operator decision

In a step-list workflow, insert **Wait for operator approval** before each group of actions that needs a human decision. Choose a 1–60 minute expiry for each decision. The run's elapsed-time limit can shorten that window. Supported actions include literal waits, Reader actions, phone health and shared screen checks. Open **Review remaining actions** in Run Detail to see the item, app, revision and phone for the current group. Approval continues the original run until the next decision or the end. Its earlier steps and budget usage remain in history. Declining or cancelling ends it. Rehearsal previews each decision and uses the actions' rehearsal handlers.

The **Review a Reader save** package checks phone health, releases the phone while it waits, then saves the selected item after approval. Other workflows can use the same phone during the wait.

The **Review a Reader mark** package uses a decision graph. Its health result determines whether the phone has enough charge to mark an item read. The review shows the remaining condition and possible action. Approval resumes the saved branch values under the same run ID, including after a host restart. One checkpoint is supported in a manual acyclic graph when every route crosses it. Loops and device fan-out need a separate follow-up workflow. [Reader graph package](../examples/template-packages/reader-reviewed-mark-r1.devicekit.json)

### Collect Reader reminders

In Reader 6 on Android 12 or later, choose a profile, enable **Allow DeviceKit to collect this profile’s reminders** and use **Post reading reminder** on an item. Allow Android notifications when prompted. Each posted notification belongs to that profile and item.

In **Phone tasks → Feed connections**, create a Reader reminders connection. Import **Collect Reader reminders**, choose the connection, assign the phone and bind its named Reader profile. Rehearsal counts the reminders it would collect. A live run adds their item names and posting times to the feed inbox. Repeated collection recognizes the same notification. Turning off collection on the phone blocks a new read. [Reminder package](../examples/template-packages/reader-reminders-r1.devicekit.json)

From a workflow's **Run** dialog, choose **Request approval**. A request for the worker check can run on this PC. Reader and shared screen checks need a saved phone assignment. The review shows the operations, selected Reader item or screen check, phone, Android user and installed app version. A local operator can choose **Approve and queue run** or **Decline request**. **Run reviews → Pending run approvals** lists requests and decision history. The normal **Run live** button still starts an immediate run.

The default decision window is 15 minutes. A pending request survives a host restart and holds no phone or worker. DeviceKit checks the workflow, shared actions, item, host pause state and phone again before queueing and before an approved action runs. A disconnect, app update or changed input can require a new request. A repeated decision returns the original receipt.

To request a separate workflow after a digest is ready, import **Collect a digest and request a follow-up**. Select its feed and a reviewable workflow in the same workspace. The parent finishes after creating the request. Open the saved digest and inspect the proposed action before approving it. Repeated proposals for the same digest and target revision share one decision. The approved workflow receives the reviewed source and digest IDs in its trigger data. [Feed review package](../examples/template-packages/feed-review-r1.devicekit.json)

### Collect personal X links

Open **Automations → Shared posts** and paste an X or Twitter post URL. Optionally add a topic. DeviceKit keeps the canonical post ID and discards the tracking query. Both phones can submit the same post to a workspace. Once dismissed, a repeat share stays dismissed. **Digest** groups the latest 20 inbox links by topic. Open the original post to act on it yourself.

Clients with workspace access can use `POST /api/v1/automations/shared-posts` with `{"url":"https://x.com/example/status/12345","topic":"Reading"}`. A first share returns HTTP 201 and a duplicate returns HTTP 200. Use `GET /api/v1/automations/shared-posts/digest` for the digest. These routes belong to the dashboard API. The separate template listener exposes its own approved templates.

Use **Save as template** in either editor or select a saved workflow from Phone tasks. Enter a non-sensitive display name. Choose a new template or append a version to an existing one. Inspect the full preview. Available scalar fields become local inputs. Private recipes support manual step lists and simple manual graphs. Advanced graph controls, templated expressions and unclassified fields can prevent saving.

For Tunotica, install **Check Tunotica edition** with WhatsApp driver 1.2.0 and configure the feed. This first workflow runs on the host with the phone disconnected. A current non-publishing day is skipped. A stale or invalid edition is blocked. To rehearse a current edition, install the bundled channel dry run. Save a private version, then choose **Install or update** to bind a phone and optionally supply a channel. A blank channel uses the extension settings. **The channel rehearsal can type and clear a draft on the phone.** Save existing work first. [Read the rehearsal guide](remote-templates.md).

To update or roll back one installation, choose the desired version, choose the existing copy, re-enter local inputs and compare the two drafts. DeviceKit protects locally edited copies from being overwritten. **Export recipe** downloads the version shown, including its display name and workspace check IDs. Use **Transfer templates** to move a template and its shared checks to another host. A database backup preserves the whole library.

## Transfer a template between hosts

Open **Automations → Templates → Browse versioned packages** to find the packages bundled with this host and any private sources synced to your workspace. Choose a release, check its source, SHA-256, actions and required driver permissions, then select **Review release → Import release → Open imported template**. Bind its inputs and phone before installing a workflow copy.

In **Phone tasks → Transfer templates**, select a private template, a package name and a release number. **Preview package** shows the complete JSON and its SHA-256. The file contains typed input definitions, the required action providers, and the selectors and matching counts needed to replay shared screen checks. Phone bindings, local workflow IDs and recorded screen text stay on the source host.

On the destination, choose **Import package** and select the file. DeviceKit checks its structure against the installed actions, verifies the recorded layouts and shows the driver versions and permissions. **Import release** adds a private library version. **Open imported template** lets you bind a phone and local inputs before installing a copy. Importing the same release again reuses it. To adopt or roll back a release on one copy, select its private version under **Install or update**. If an imported workflow's driver changes while a run is queued, the worker blocks the run before dispatch.

**Export recipe** in the install view still downloads the local recipe format. Shared check IDs in that format refer to the current workspace. Use **Export package** to transfer those checks.

For a workflow that calls another workflow, install the child from its versioned package first. Select that copy in the graph's **Call flow** node and save the parent as a private template. The parent package records the child's name, release and SHA-256. On another host, install the child with local inputs, import the parent and select the matching copy under **Install or update**. Both use the same phone. Editing or rebinding the child requires a new review before a fresh manual parent run. A run already queued retains its reviewed steps and checks the phone binding before executing them.

The bundled examples include a worker check, a Reader save action and a Tunotica channel rehearsal. Tunotica release 4 uses WhatsApp driver 1.5.0 and supports reviewed remote runs with a phone, Android profile and destination bound on the host. Older Tunotica releases 1, 2 and 3 use driver versions 1.2.0, 1.3.0 and 1.4.0 respectively. [Worker check](../examples/template-packages/worker-check-r1.devicekit.json) · [Reader action](../examples/template-packages/reader-save-r1.devicekit.json) · [Tunotica channel rehearsal](../examples/template-packages/tunotica-channel-r4.devicekit.json)

The [worker group](../examples/template-packages/worker-group-r1.devicekit.json) calls worker-check release 1. Install the worker check and then bind it to the group under **Install or update** to try a nested package without a phone.

To reuse a decision, connect **If** or **Switch** to actions in the graph editor. Build rules over an incoming field such as `input.collected`. Numeric and boolean comparisons travel with the package. Text comparisons become local inputs that you fill in on installation. Switch ports retain their order and display as **Case 1**, **Case 2**, and so on. To rejoin alternative paths, use **Merge**, choose **First non-null** and set its run-after policy to **Always**. **Flow Output** returns the incoming result to a calling workflow.

## Inspect and stage a screen repair

In **Record or repair**, choose a phone and **Pick from a screen image**. Click a highlighted element or choose the same resource ID in the list. Password fields, an unstable frame and duplicate matches prevent selection or recording. The image is for the current preview. Saved fixtures retain the package, resource counts and observed app version code when the phone reports one.

If the same element also appears on another screen, select an **Additional required landmark** from the passing layout. For example, a Reader check can require both the item key and its saved marker. To restrict the check to tested builds, select the observed app version when recording. A later repair can extend the supported range to the newly observed version.

Open the other screen, select the existing check and choose **Reject this layout**. DeviceKit saves it as a regression case after verifying that it fails the current check. **Test offline** shows the expected outcome for each layout. A repair must still accept every passing layout and reject every saved counterexample. Version 6 packages carry selected landmarks, app version ranges and resource counts. Version 8 also carries recorded taps. Phone readiness shows the required app and version for a recorded step list. Before replaying a tap, DeviceKit checks the exact app version and verifies that the target is unique, enabled, clickable and unobstructed.

Choose **Apply check repair to** or **Apply Reader repair to** to test a revision on one connected phone. DeviceKit follows its physical identity across connection names. Other phones keep the default revision. Review the trial's run, then choose **Review default version** to promote it or restore an older revision. Already queued runs keep their original selection.

## Test a draft with sample data

Open **Test with sample data** in the step or graph editor. Choose the whole workflow or one step and enter its JSON input. Run the test. Each time it reaches an action, enter an example output such as `{"out": {"saved": true}}`, or select **Action failure** to exercise an error branch. Open any step in the trace to see its inputs, rendered parameters and output ports.

On a saved workflow, give a finished test a **New case name** and choose **Save test case**. Open the same workflow later, select the saved case and run it against the current draft. DeviceKit reports the IDs of steps whose routing, inputs, parameters or outputs changed. Cases belong to their workflow and workspace. Use sample values you are comfortable storing there.

To inspect a step that depends on an earlier result, open a saved whole-workflow case, select the step under **What to test** and leave **Use earlier results from this saved case** checked. DeviceKit replays the earlier sample values, evaluates the selected step in that context and compares it with the saved expectation for that step. It stops there. The phone stays idle. For a standalone input, clear the checkbox and enter the step input directly.

Simulation runs routing and expressions locally. All device, extension, network and child workflow actions take their results from your samples. Use a supported phone rehearsal to check actual app behavior.

## Review automatic runs

Saving or cloning a graph does not enable its triggers. Choose **Review triggers → Compare draft and active**. Check both definitions, intervals, hook ownership and the five-field cron expression in UTC. **Activate this draft** publishes it. Removing a graph hook and publishing revokes its token. An independent hook is preserved. **Retire all triggers** revokes both types of hook and disables intervals. Queued work is unchanged.

Enabling an interval or explicitly creating an independent webhook can activate a manual workflow. Later edits require publication to change automatic runs. Shared check repairs apply to new runs across active and draft workflows. On a single-host restart, eligible unclaimed automation jobs up to 15 minutes old resume. Other interrupted runs fail for review. Check the phone or provider before retrying any operation with external effects.

## Verification

Before upgrading a Windows host, run this from the `backend` directory to back up its SQLite database and test the upgrade on a restored copy.

```powershell
.\.venv\Scripts\python.exe -m devicekit.backup.upgrade --database .\devicekit.db --backup-dir "$env:LOCALAPPDATA\DeviceKit\backups"
```

The result gives the private archive path, source and target schema revisions, and preserved workflow, schedule, library, run and extension row counts. A passing rehearsal checks the archive against its manifest, the restored database structure and SQLite integrity. DeviceKit uses a temporary database for the migration. Keep the retained archive private because it contains the host's stored settings.

### Portable cases and scheduled checks

In **Save as template**, select the saved regression cases to ship with a package. Exported cases accept scalar outcomes, bounded numbers and explicit example text beginning with `sample:`. DeviceKit checks each case before import and again with the destination's input bindings before installation. The installed workflow exposes those cases in **Test with sample data**. The checked-in Reader release contains two successful scenarios and a changed-control failure. [Reader template with regression cases](../examples/template-packages/reader-save-r2.devicekit.json)

Install **Phone health report** to read battery, temperature, storage and display readiness over ADB. Install **Reader saved-item smoke test** to check an item without pressing Save. Assign the phone and run the workflow once before adding an interval. The run detail displays the structured fields returned by each action. Unsupported phone measurements appear as unavailable. [Health package](../examples/template-packages/device-health-report-r1.devicekit.json) · [Reader smoke package](../examples/template-packages/reader-saved-smoke-r1.devicekit.json)

### Local files, shared links and incoming webhooks

Open **Phone tasks → Feed connections → Add a feed connection**. Choose **Selected feed file** for a local RSS, Atom or JSON Feed document, **Shared link** to submit a chosen title and URL, or **Incoming webhook** for another local application. Stage items, then select **Create collection workflow**. Rehearsing previews the pending count. Running the collector publishes up to 200 items to the workspace inbox in one transaction. The same digest template works with all three sources. [Example feed file](../examples/sources/reader-sample.json) · [Digest package](../examples/template-packages/feed-digest-r1.devicekit.json)

A webhook accepts one item per JSON POST. Issue its delivery key from the connection panel and send it in the Authorization bearer header to the displayed path. Each item needs a stable ID and title. Optional fields are an absolute web URL and a publication time with a time zone. A webhook configured with a maximum item age requires the publication time. Keys can expire, be replaced or be revoked. Disabling the connection revokes its key. The endpoint stages items. A separate workflow collects them.

```json
{"id":"edition-42","title":"Morning edition","url":"https://example.org/editions/42","published_at":"2026-12-14T08:00:00Z"}
```

Each connection accepts 30 deliveries per minute and holds up to 1,000 pending items. Submitting the same item ID again returns its duplicate count. Each file must fit within 512 KiB. The uploader reads the file chosen in the browser and the host retains its normalized entries. The packaged host serves these routes on loopback.

### Child workflow revisions

Queuing a manual graph captures its child and grandchild definitions. Activation captures the child definitions that the parent's automatic triggers will use. **Run Detail → Pinned child workflows** lists their names and revision fingerprints. Editing a child after queuing leaves that run on its captured definition. Publishing the parent again adopts the updated child for future automatic runs. Removing a child or changing its phone binding stops the affected child operation. Each fan-out branch inherits the captured definitions and its parent's call stack.

### Local trial results

After installing the review inbox on the local worker, an assigned run of **Field notes** completed on the original physical Reader phone. The item was saved before and after, with zero save taps on action revision 2. The isolated browser test also recorded and reloaded an observation, generated a digest and dismissed a shared post.

The initial local release passed 238 backend tests covering automations, extensions, workers, approvals, backups and database migration. Its browser trial covered recording, repair, installation, publication and retirement at desktop and mobile widths. One connected Android phone passed a read-only capture and a queued verification on Home or Settings. Two simulated devices covered the layout change. The roadmap records subsequent physical Reader runs, dashboard checks and migration rehearsals. [Current verification results](plans/29-maintainable-phone-automations.md)

For a repeatable browser smoke test, build the frontend, install the backend test dependencies including pytest, then run `python scripts/test_phone_tasks_browser.py` from the repository root. The test uses a temporary SQLite database, a local test server and sample screens. Set `CHROME_PATH` when Chrome is outside the default Windows installation. The device-free regression workflow runs on pushes and pull requests.

## Reader account requirements

A profile-bound Reader workflow exports a `reader-profile` requirement. Install the copy on the destination host, open **Assign a phone**, verify the Android user and bind the active Reader profile under a local name. Rehearsal, live runs and trigger activation check this requirement. [Reader profile package](../examples/template-packages/reader-profile-save-r1.devicekit.json)

## Paired installations and shared links

After pairing the full Android agent, unlock its Android user. Under **Phone tasks → Paired installations**, inspect the connected phone and confirm the installation. The host verifies a fresh challenge using that installation's enrollment key. Import **Check paired agent heartbeat** and select the linked installation. Its run reports the age of the last contact. A contact older than 90 seconds blocks the check. [Heartbeat package](../examples/template-packages/paired-agent-heartbeat-r1.devicekit.json)

On the phone, use the Android share menu for a single HTTP or HTTPS link, choose **Save link to DeviceKit**, review the URL and tap **Save for paired host**. The phone keeps up to 100 confirmed links locally. To withdraw one, open **Pending shared links** in the agent's navigation menu. The pending list belongs to the current enrollment key.

On the host, open an enabled **Shared link** connection, select its paired installation and choose **Review links from phone**. Import the displayed batch to stage up to eight links, then run the connection's collection workflow. If the connection drops during acknowledgment, review the batch again. The host remembers which shares it already accepted.

Choose **Shared links with X review** to send direct X post links to the workspace's review inbox when the collector runs. The connection name becomes the topic. Two links to the same post share one review item, including links from different connections. Dismissed posts stay dismissed. Other web links remain available in the connection's feed inbox.

## Reader checks with USB unplugged

After pairing, link the installation in **Paired installations** and name the active Reader profile on an assigned workflow. Open the time-limited Reader session from the Windows host and approve it on the phone. In the library, import **Check a Reader item through its paired agent**, select the linked installation and profile, choose Field Notes or Reading List, and select **saved** or **read**. Run the installed workflow. Its receipt includes the item, state, app version and Android user serial. A negative answer produces an expected block. [Reader package](../examples/template-packages/reader-agent-status-r1.devicekit.json) · [Session commands](windows-host.md#check-reader-through-the-paired-agent)

## Host API

The dashboard uses `GET /automations/library`, `POST /automations/library/{operation}` and `GET` or `POST /automations/{id}/activation`. Template and screen operations include `capture`, `record`, `select`, `save`, `install`, `replay`, `export-bundle` and `import-bundle`. For versioned changes, preview first and repeat the request with the returned fingerprint and `commit=true`. Activation takes a fingerprint and the action `publish` or `retire`. `phone-readiness` previews a phone and profile. Pass its fingerprint to `assign-phone` to bind the reviewed target.

The pencil on the workflow list opens its ordered steps. Graphs with a single chain of actions can be edited here or on the canvas. Branches and execution rules appear in a read-only list with a link to the graph editor. Both editors check the saved revision on writes. If another tab saves first, reload and review its edits.

Keep the dashboard on loopback. Private recipes are local to this host. They do not enable the separate HTTPS listener. Use the [remote template guide](remote-templates.md) for pairing and approvals.
