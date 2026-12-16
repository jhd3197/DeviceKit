"""Reserve estimated model work before dispatch and retain uncertain charges after errors."""
import math
import time
import uuid

from devicekit.db import lock_for_edit, session_scope
from devicekit.models.automation import RunBudget
from devicekit.services import run_limits
from devicekit.services.run_outcomes import BlockRun

OUTPUT_TOKENS = 192


def summary(entries):
    return {"tokens":sum(e["tokens"] for e in entries), "microusd":sum(e["microusd"] for e in entries),
            "entries":entries}


def microusd(cost):
    if type(cost) not in (int, float) or not 0 <= cost <= 1e300:
        raise ValueError("Unusable model cost estimate.")
    return math.ceil(cost * 1_000_000)


def estimate(model, input_tokens):
    try:
        from prompture.infra.budget import estimate_call_cost
        quote = estimate_call_cost(model, input_tokens, OUTPUT_TOKENS)
        if not quote.rates_available or quote.cost_status != "estimated" or quote.currency != "USD":
            raise ValueError("Missing or partial price data.")
        return microusd(quote.total_cost)
    except Exception:
        raise BlockRun("model_price_unavailable", "DeviceKit could not price this repair model. Review its pricing or use a local selector.") from None


def reserve(model, system, prompt):
    budget = run_limits.current()
    if not budget or not all(budget["limits"][name] for name in ("repairs","repair_cents","repair_tokens")):
        raise BlockRun("model_budget_disabled", "Set a positive repair model allowance for this workflow or choose a selector locally.")
    run_limits.check_deadline()
    # The payload contains only ASCII JSON resource IDs. Reserve its byte length and message overhead
    # instead of equating a tokenizer heuristic with the provider's eventual bill.
    input_tokens = len(system.encode()) + len(prompt.encode()) + 256
    tokens = input_tokens + OUTPUT_TOKENS
    if tokens > budget["limits"]["repair_tokens"]:
        raise BlockRun("run_limit_repair_tokens", "The estimated request exceeds this run’s repair token allowance.")
    cost = estimate(model, input_tokens)
    with session_scope() as s:
        row = lock_for_edit(s,s.query(RunBudget).filter_by(id=budget["root_id"])).one()
        limits = run_limits.policy(row.limits)
        current = summary(row.model_usage or [])
        if time.time() >= row.deadline_at:
            raise BlockRun("run_timeout", "The workflow reached its elapsed-time limit.")
        if row.repairs >= limits["repairs"]:
            raise BlockRun("run_limit_repairs", "The run reached its repair request limit.")
        if current["tokens"] + tokens > limits["repair_tokens"]:
            raise BlockRun("run_limit_repair_tokens", "The remaining repair token allowance cannot cover this request.")
        if current["microusd"] + cost > limits["repair_cents"] * 10000:
            raise BlockRun("run_limit_repair_cost", "The remaining estimated repair budget cannot cover this request.")
        entry = {"id":uuid.uuid4().hex,"state":"reserved","model":model,"tokens":tokens,"microusd":cost,
                 "reserved_tokens":tokens,"reserved_microusd":cost,"started_at":time.time()}
        row.model_usage = [*current["entries"],entry]
        row.repairs += 1
        return row.id, entry["id"]


def finish(charge, provider_session):
    root, key = charge
    with session_scope() as s:
        row = lock_for_edit(s,s.query(RunBudget).filter_by(id=root)).one()
        entries = list(row.model_usage or [])
        index = next(i for i, entry in enumerate(entries) if entry["id"] == key)
        entry = dict(entries[index])
        if entry["state"] != "reserved":
            return
        tokens = provider_session.total_tokens
        reported = type(tokens) is int and tokens > 0
        if reported:
            entry["tokens"] = tokens
        entry.update(state="usage unavailable", finished_at=time.time())
        records = provider_session.usage_records
        if reported and records:
            # Prompture can return zero for an unpriced model. Keep the full reservation in that case.
            statuses = [(r.get("metadata") or {}).get("cost_status") for r in records]
            try:
                cost = microusd(provider_session.cost)
            except ValueError:
                cost = None
            if cost is not None and all(status in {"estimated","reported"} for status in statuses) and (cost or not entry["reserved_microusd"]):
                entry.update(state="usage recorded", microusd=cost)
            else:
                entry["state"] = "tokens recorded, cost reserved"
        entries[index] = entry
        row.model_usage = entries
