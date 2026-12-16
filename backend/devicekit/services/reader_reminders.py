"""Collect only opt-in, app-owned Reader reminders from the assigned Android profile."""
from datetime import datetime, timezone
import re
import time

from devicekit.db import session_scope
from devicekit.services import app_accounts, feed_connections, feed_documents, workflow_screen
from devicekit.services.run_outcomes import BlockRun, SkipRun

ACTION = "collect_reader_reminders"
KIND = "reader-reminders"
TITLES = {"field-notes":"Field Notes","reading-list":"Reading List"}
FAILURES = {"locked":("phone_locked","Unlock the assigned Android profile."),
            "not_allowed":("reader_reminders_disabled","Enable reminder collection in the named Reader profile."),
            "profile_changed":("app_account_changed","Switch back to the reviewed Reader profile.")}


def entries(raw, account, now, age):
    match = re.fullmatch(r"Result: Bundle\[\{reminders=([A-Za-z0-9_,|-]{1,240})\}\]",raw.strip())
    if not match:
        raise BlockRun("reader_reminders_unavailable","Reader could not return its owned reminder list.")
    status, *rows = match[1].split("|")
    if status in FAILURES:
        raise BlockRun(*FAILURES[status])
    if status != "ok" or len(rows) > 2:
        raise BlockRun("reader_reminders_unavailable","Reader returned an unsupported reminder report.")
    normalized, items, events = [], set(), set()
    for row in rows:
        item, sep, rest = row.partition(",")
        occurrence, _, stamp = rest.partition(",")
        if (not sep or item not in TITLES or item in items or occurrence in events or
                not re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}",occurrence)
                or not re.fullmatch("[1-9][0-9]{11,12}",stamp) or int(stamp) > (now+300)*1000):
            raise BlockRun("reader_reminders_unavailable","Reader returned an invalid reminder identity or timestamp.")
        items.add(item)
        events.add(occurrence)
        normalized.append((f"reader/{account}/{occurrence}", "Reading reminder · "+TITLES[item], None,
                           datetime.fromtimestamp(int(stamp)/1000,timezone.utc).isoformat()))
    return feed_documents.normalize(normalized,"",now=now,max_age_hours=age)


def _source(s, scope, config, *, lock=False):
    source = feed_connections._source(s,scope,config.get("source_id"),lock=lock)
    feed_connections._check(source,config.get("source_revision"))
    if source.kind != KIND:
        raise BlockRun("reader_reminder_source_required","Choose a Reader reminders connection in this workspace.")
    if source.last_attempt_at is not None and time.time() < source.last_attempt_at + 60*source.min_interval_minutes:
        raise SkipRun("feed_rate_limit","This reminder source is within its minimum polling interval.")
    return source


def _collect(client,config,device,rehearse):
    scope = workflow_screen.current_owner_scope()
    if not scope:
        raise BlockRun("workflow_required","Run the saved workflow on its assigned Reader phone.")
    try:
        with session_scope() as s:
            source = _source(s,scope,config)
            age = source.max_age_hours
        binding, connection = workflow_screen.bound_reader_profile(device)
        nonce, proof = app_accounts.guard_proof(client,binding,connection,scope)
        command = ["-t",str(connection[1]),"shell","content","call","--user",str(binding["android_user"]),
                   "--uri","content://org.devicekit.reader.account","--method","reminders",
                   "--extra","nonce:s:"+nonce,"--extra","proof:s:"+proof]
        raw = client.run_adb_command(command)
        if workflow_screen.bound_reader_profile(device) != (binding,connection):
            raise BlockRun("app_account_changed","The assigned Reader context changed during collection.")
        now = time.time()
        values, details = entries(raw,binding["app_account"]["id"],now,age)
        workflow_screen.check_current_authorization()
        with session_scope() as s:
            source = _source(s,scope,config,lock=True)
            counts = feed_connections.publish_entries(s,source,values,now,rehearse)
            if not rehearse:
                source.last_attempt_at = source.last_success_at = now
            return {**counts,"expired":details["skipped"]["stale"]}
    except app_accounts.AccountChanged as exc:
        raise BlockRun("app_account_changed",str(exc)) from None
    except ValueError as exc:
        raise BlockRun("feed_unavailable",str(exc)) from None


def collect(client,config,device):
    return _collect(client,config,device,False)


def rehearse(client,config,device):
    return _collect(client,config,device,True)
