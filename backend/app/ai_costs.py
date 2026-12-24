"""SS-013 exact Decimal cost ledger and per-workspace/run reservation fences.

Internal contracts only. No default prices, payment, provider SDK or budget
approval UI. One reservation per actual provider attempt; ambiguous submissions
retain their reservation until reconciled. Usage is recorded even after source
edits or revocation. No provider calls under database locks.
"""
from decimal import Decimal, localcontext
import json
import re
from sqlalchemy import text
from sqlalchemy.orm import Session
from .processing_queue import _lock_task
from .ai_results import _identity

def _current_input(db,task,identity):
    if task['pool'] in ('image','gif','video'):
        from .ai_media_contract import current_media_context
        return current_media_context(db,task,lock=True)==identity.context_hash
    if task['pool']!='text':
        return True
    from .ai_text import load_text_input
    prepared=load_text_input(db,task,lock=True)
    return prepared is not None and (prepared.input_hash,prepared.context_hash)==(identity.input_hash,identity.context_hash)

UNITS = frozenset(("input_tokens","cached_input_tokens","output_tokens","reasoning_tokens",
                   "images","frames","audio_seconds","tool_calls","requests"))
MARKUP = Decimal("0.30")
NUMBER = re.compile(r"^(?:0|[1-9][0-9]{0,11})(?:\.[0-9]{1,12})?$")

def amount(value):
    if isinstance(value,bool) or not isinstance(value,(str,int,Decimal)):
        raise ValueError("Exact non-negative decimal required")
    s=format(value,"f") if isinstance(value,Decimal) else str(value)
    if not NUMBER.fullmatch(s):
        raise ValueError("Invalid decimal quantity")
    return Decimal(s)

def quantities(value):
    if not isinstance(value,dict) or not value or not set(value)<=UNITS:
        raise ValueError("Invalid usage units")
    return {key:amount(item) for key,item in value.items()}

def canonical(value):
    return {key:format(item.normalize(),"f") if item else "0" for key,item in sorted(value.items())}

def calculate(rates,units,eligible):
    rates=quantities(rates)
    units=quantities(units)
    if not set(units)<=set(rates):
        raise ValueError("Unit missing from immutable price version")
    with localcontext() as ctx:
        ctx.prec=80
        direct=sum((units[k]*rates[k] for k in units),Decimal(0))
        markup=direct*MARKUP if eligible else Decimal(0)
        return direct,markup,direct+markup

def _exceeds(budget,delta_reserved=Decimal(0),delta_spent=Decimal(0)):
    with localcontext() as ctx:
        ctx.prec=80
        return budget["spent_usd"]+budget["reserved_usd"]+delta_reserved+delta_spent>budget["cap_usd"]

def _budget_rows(db,workspace,job):
    w=db.execute(text("SELECT * FROM ai_workspace_budgets WHERE workspace_id=:w FOR UPDATE"),{"w":workspace}).mappings().one_or_none()
    r=db.execute(text("SELECT * FROM ai_run_budgets WHERE job_id=:j AND workspace_id=:w FOR UPDATE"),
                 {"j":job,"w":workspace}).mappings().one_or_none()
    return w,r

def _change_counters(db,workspace,job,reserved_delta,spent_delta):
    p={"w":workspace,"j":job,"reserve":reserved_delta,"spent":spent_delta}
    for table,scope in (("ai_workspace_budgets","workspace_id=:w"),("ai_run_budgets","job_id=:j AND workspace_id=:w")):
        db.execute(text(f"UPDATE {table} SET reserved_usd=reserved_usd+:reserve,spent_usd=spent_usd+:spent WHERE {scope}"),p)

def reserve_call(engine,identity,owner,*,price_id,max_units,call_key="primary",alternate_model_id=None,approval_guard=None):
    """Reserve maximum marked-up charge before an individual call."""
    if not isinstance(call_key,str) or not 1<=len(call_key)<=128:
        raise ValueError("Invalid call key")
    if alternate_model_id is not None and (call_key!="escalation" or approval_guard is None):
        raise ValueError("Alternate model requires an independently approved escalation")
    units=canonical(quantities(max_units))
    with Session(engine) as db:
        task=_lock_task(db,identity.task_id,owner)
        if not task or _identity(db,task,identity.input_hash,identity.context_hash)!=identity or not _current_input(db,task,identity):
            return None
        if approval_guard is not None and not approval_guard(db,task):
            return None
        price=db.execute(text("""SELECT * FROM ai_price_catalog p WHERE p.id=:id AND p.model_revision_id=:m
            AND p.effective_at<=now() AND p.verified_at<=now()
            AND NOT EXISTS(SELECT 1 FROM ai_price_catalog n WHERE n.model_revision_id=p.model_revision_id
                AND n.mode=p.mode AND n.effective_at<=now() AND n.verified_at<=now() AND n.effective_at>p.effective_at)"""),
            {"id":price_id,"m":alternate_model_id or identity.model_revision_id}).mappings().one_or_none()
        if price is None:
            raise ValueError("Current verified price snapshot required")
        direct,_,total=calculate(price["rates"],units,price["markup_eligible"])
        prior=db.execute(text("""SELECT id,price_id,max_units,status,stage_reuse_key FROM ai_cost_reservations
            WHERE task_id=:id AND task_attempt=:attempts AND call_key=:call_key"""),{**task,"call_key":call_key}).mappings().one_or_none()
        if prior:
            if prior["price_id"]!=price_id or prior["max_units"]!=units or prior["stage_reuse_key"]!=identity.reuse_key:
                raise ValueError("Conflicting reservation identity")
            return prior["id"] if prior["status"]=="reserved" else None
        # A crash or ambiguous prior submission must not silently trigger a
        # second paid call. Even settled usage without a committed result
        # requires explicit recovery; do not silently buy the same result again.
        if db.execute(text("""SELECT EXISTS(SELECT 1 FROM ai_cost_reservations
            WHERE task_id=:id AND call_key=:call_key AND status IN ('reserved','submitted','ambiguous','settled'))"""),
            {**task,"call_key":call_key}).scalar_one():
            return None
        w,r=_budget_rows(db,task["workspace_id"],identity.job_id)
        if not w or not r:
            return None
        if any(_exceeds(b,delta_reserved=total) for b in (w,r)):
            db.execute(text("UPDATE analysis_runs SET budget_approved=false,updated_at=now() WHERE job_id=:j"),{"j":identity.job_id})
            db.commit()
            return None
        params={**task,"job":identity.job_id,"price":price_id,"units":json.dumps(units),
                "direct":direct,"total":total,"call_key":call_key,"reuse_key":identity.reuse_key}
        rid=db.execute(text("""INSERT INTO ai_cost_reservations(task_id,batch_id,workspace_id,connection_id,post_id,
            comment_id,content_version,stage,job_id,task_attempt,lease_owner,call_key,stage_reuse_key,price_id,max_units,max_direct_usd,reserved_usd,status)
            VALUES(:id,:batch_id,:workspace_id,:connection_id,:post_id,:comment_id,:content_version,:pool,:job,
            :attempts,:lease_owner,:call_key,:reuse_key,:price,CAST(:units AS jsonb),:direct,:total,'reserved') RETURNING id"""),params).scalar_one()
        _change_counters(db,task["workspace_id"],identity.job_id,total,Decimal(0))
        db.commit()
        return rid

def mark_submitted(engine,identity,owner,reservation_id,*,approval_guard=None):
    """One-way dispatch latch; a second invocation must not resend."""
    with Session(engine) as db:
        task=_lock_task(db,identity.task_id,owner)
        if not task or _identity(db,task,identity.input_hash,identity.context_hash)!=identity or not _current_input(db,task,identity):
            return False
        if approval_guard is not None and not approval_guard(db,task):
            return False
        w,r=_budget_rows(db,task["workspace_id"],identity.job_id)
        if not w or not r or any(_exceeds(b) for b in (w,r)):
            return False
        row=db.execute(text("""UPDATE ai_cost_reservations SET status='submitted',submitted_at=now()
            WHERE id=:rid AND task_id=:id AND task_attempt=:attempts AND lease_owner=:lease_owner
                AND stage_reuse_key=:reuse_key AND status='reserved' RETURNING id"""),
            {**task,"rid":reservation_id,"reuse_key":identity.reuse_key}).scalar_one_or_none()
        db.commit()
        return row is not None

def _lock_reservation(db,reservation_id,workspace):
    # Reconciliation survives stale tasks/disconnect. Serialize against reserve.
    db.execute(text("SELECT id FROM workspaces WHERE id=:w FOR UPDATE"),{"w":workspace}).scalar_one_or_none()
    return db.execute(text("""SELECT r.*,p.rates,p.markup_eligible,m.provider,p.model_revision_id
        FROM ai_cost_reservations r JOIN ai_price_catalog p ON p.id=r.price_id
        JOIN model_registry m ON m.id=p.model_revision_id
        WHERE r.id=:id AND r.workspace_id=:w FOR UPDATE OF r"""),
        {"id":reservation_id,"w":workspace}).mappings().one_or_none()

def mark_ambiguous(engine,workspace,reservation_id):
    with Session(engine) as db:
        row=_lock_reservation(db,reservation_id,workspace)
        if not row or row["status"] not in ("submitted","ambiguous"):
            return False
        db.execute(text("UPDATE ai_cost_reservations SET status='ambiguous' WHERE id=:id"),{"id":reservation_id})
        db.commit()
        return True

def release_unsubmitted(engine,workspace,reservation_id):
    """Only a never-submitted attempt can be released without provider proof."""
    with Session(engine) as db:
        row=_lock_reservation(db,reservation_id,workspace)
        if not row or row["status"]!="reserved":
            return False
        w,r=_budget_rows(db,workspace,row["job_id"])
        if not w or not r:
            raise ValueError("Missing budget")
        _change_counters(db,workspace,row["job_id"],-row["reserved_usd"],Decimal(0))
        db.execute(text("UPDATE ai_cost_reservations SET status='released',finished_at=now() WHERE id=:id"),{"id":reservation_id})
        db.commit()
        return True

def settle_usage(engine,workspace,reservation_id,*,provider_request_id,actual_units):
    """Persist actual usage exactly once, even if the stage lease has expired."""
    if not isinstance(provider_request_id,str) or not 1<=len(provider_request_id)<=256:
        raise ValueError("Provider request identity required")
    units=canonical(quantities(actual_units))
    with Session(engine) as db:
        row=_lock_reservation(db,reservation_id,workspace)
        if not row:
            return None
        if db.execute(text("SELECT EXISTS(SELECT 1 FROM ai_microbatch_items WHERE reservation_id=:id)"),{"id":reservation_id}).scalar_one():
            raise ValueError("Shared call must be reconciled atomically")
        if row["status"]=="settled":
            existing=db.execute(text("SELECT id,units,provider_request_id FROM ai_cost_events WHERE reservation_id=:id"),
                                {"id":reservation_id}).mappings().one()
            if existing["units"]!=units or existing["provider_request_id"]!=provider_request_id:
                raise ValueError("Conflicting actual usage")
            return existing["id"]
        if row["status"] not in ("submitted","ambiguous"):
            return None
        if not set(row["max_units"])<=set(units):
            raise ValueError("Actual usage must account for every reserved unit")
        direct,markup,total=calculate(row["rates"],units,row["markup_eligible"])
        w,r=_budget_rows(db,workspace,row["job_id"])
        if not w or not r:
            raise ValueError("Missing budget")
        event=db.execute(text("""INSERT INTO ai_cost_events(reservation_id,task_id,provider,provider_request_id,
            units,direct_usd,markup_usd,total_usd) VALUES(:reservation,:task,:provider,:request,
            CAST(:units AS jsonb),:direct,:markup,:total) RETURNING id"""),
            {"reservation":reservation_id,"task":row["task_id"],"provider":row["provider"],"request":provider_request_id,
             "units":json.dumps(units),"direct":direct,"markup":markup,"total":total}).scalar_one()
        _change_counters(db,workspace,row["job_id"],-row["reserved_usd"],total)
        db.execute(text("UPDATE ai_cost_reservations SET status='settled',finished_at=now() WHERE id=:id"),{"id":reservation_id})
        if any(_exceeds(b,delta_reserved=-row["reserved_usd"],delta_spent=total) for b in (w,r)):
            # Actual usage cannot be erased or rejected because estimates were low.
            db.execute(text("UPDATE analysis_runs SET budget_approved=false,updated_at=now() WHERE job_id=:j"),{"j":row["job_id"]})
        db.commit()
        return event
