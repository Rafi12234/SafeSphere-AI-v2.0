"""SS-016 optional same-context online microbatch.

One actual provider request, independent validated item results and an atomic
shared receipt. Per-comment token allocation is explicitly not measured usage;
integer allocation preserves every actual provider unit and exact total charge.
Never silently retry a submitted or ambiguous group.
"""
from decimal import Decimal
from dataclasses import dataclass
import json,math,re
from sqlalchemy import text
from sqlalchemy.orm import Session
from . import a1_provider as a1
from .ai_text import prepare_text_stage,TextStageOutput,validate_against_input
from .ai_results import _identity,digest,commit_result
from .ai_costs import (_current_input,_budget_rows,_change_counters,_exceeds,_lock_reservation,
    reserve_call,release_unsubmitted,calculate,canonical,quantities)
from .processing_queue import claim_task,_lock_task,settle_task

@dataclass(frozen=True)
class BatchApproval:
    id:object
    max_items:int
    max_input_tokens:int
    max_output_tokens:int

def approval_for(db,approval):
    row=db.execute(text("""SELECT id,max_items,max_input_tokens,max_output_tokens FROM ai_a1_microbatch_approvals
        WHERE approval_id=:a AND batch_prompt_key=:p AND approved_at<=now()
          AND expires_at>now() AND revoked_at IS NULL ORDER BY approved_at DESC LIMIT 1 FOR SHARE"""),
        {"a":approval.approval_id,"p":a1.BATCH_PROMPT_KEY}).mappings().one_or_none()
    return BatchApproval(**row) if row else None

def eligible(prepared):
    return (0<len(prepared.text)<=1200 and not prepared.text_truncated
        and not prepared.context_truncated and not prepared.parent_missing and not prepared.signals)

def body_for(items,approval,batch):
    if not 2<=len(items)<=min(25,batch.max_items):
        raise ValueError("Microbatch item bound")
    if len({i.comment_id for i,p in items})!=len(items) or len({p.context_hash for i,p in items})!=1 or not all(eligible(p) for i,p in items):
        raise ValueError("Microbatch requires distinct items and same context")
    data={"items":[{"comment_id":str(i.comment_id),"content_version":i.content_version,**p.prompt_data()} for i,p in items]}
    body={"model":approval.model_id,"input":[{"role":"system","content":a1.TEXT_INSTRUCTION+" "+a1.POLICY_TEXT+" "+a1.BATCH_INSTRUCTION},
        {"role":"user","content":json.dumps(data,ensure_ascii=False,separators=(",",":"))}],
        "text":{"format":{"type":"json_schema","name":"safesphere_a1_microbatch","strict":True,"schema":a1.BATCH_SCHEMA}},
        "store":False,"background":False,"stream":False,"service_tier":"default","truncation":"disabled",
        "max_output_tokens":batch.max_output_tokens,"tools":[]}
    size=len(json.dumps(body,ensure_ascii=False,separators=(",",":")).encode())
    if size> a1.MAX_REQUEST_BYTES or size+256>batch.max_input_tokens:
        raise ValueError("Microbatch reviewed input bound")
    return body

def outputs_for(response,items):
    """Missing, invalid and duplicate items cannot become successful receipts."""
    raw=a1.structured_output(response,max_text_bytes=196608)
    if not isinstance(raw,dict) or set(raw)!={"items"} or not isinstance(raw["items"],list) or len(raw["items"])>50:
        raise ValueError("Invalid microbatch response shape")
    expected={str(i.comment_id):(i,p) for i,p in items}
    seen=set();outputs={}
    for row in raw["items"]:
        if not isinstance(row,dict) or not isinstance(row.get("comment_id"),str):
            continue
        key=row["comment_id"]
        if key not in expected:
            continue
        if key in seen:
            outputs.pop(key,None)
            continue
        seen.add(key)
        ident,prepared=expected[key]
        try:
            value=TextStageOutput.model_validate(row)
            if value.content_version!=ident.content_version:
                raise ValueError("Wrong content version")
            outputs[key]=validate_against_input(value,prepared).model_dump(mode="json")
        except (ValueError,TypeError,KeyError,AttributeError):
            continue
    return outputs

def allocate(units,count):
    if not 2<=count<=25 or set(units)!={"input_tokens","cached_input_tokens","output_tokens"} or any(type(v) is not int or v<0 for v in units.values()):
        raise ValueError("Invalid actual shared units")
    return [{key:value//count+int(i<value%count) for key,value in units.items()} for i in range(count)]

def latch(engine,items,reservations,approval,batch,body):
    """Atomically validate every fence and mark all reservations submitted."""
    if len(items)!=len(reservations):
        raise ValueError("Reservation mismatch")
    with Session(engine) as db:
        rows=[]
        for (ident,prepared,task),rid in zip(items,reservations):
            row=_lock_task(db,ident.task_id,task["lease_owner"])
            if row is None or _identity(db,row,ident.input_hash,ident.context_hash)!=ident or not _current_input(db,row,ident):
                return None
            if a1._approved(db,row,ident)!=approval or approval_for(db,approval)!=batch:
                return None
            rows.append(row)
        first=rows[0]
        if any((r["batch_id"],r["workspace_id"],r["connection_id"],r["post_id"])!=(first["batch_id"],first["workspace_id"],first["connection_id"],first["post_id"]) for r in rows):
            raise ValueError("Mixed scope")
        if db.execute(text("SELECT lane FROM analysis_batches WHERE id=:b"),{"b":first["batch_id"]}).scalar_one()!="history":
            return None
        job=items[0][0].job_id
        w,r=_budget_rows(db,first["workspace_id"],job)
        if not w or not r or any(_exceeds(x) for x in (w,r)):
            return None
        params={**first,"job":job,"approval":batch.id,"hash":digest(body),"count":len(rows)}
        group=db.execute(text("""INSERT INTO ai_microbatch_calls(job_id,batch_id,workspace_id,connection_id,post_id,
            approval_id,body_hash,item_count,status) VALUES(:job,:batch_id,:workspace_id,:connection_id,:post_id,
            :approval,:hash,:count,'submitted') RETURNING id"""),params).scalar_one()
        for ordinal,((ident,_,task),rid,row) in enumerate(zip(items,reservations,rows)):
            updated=db.execute(text("""UPDATE ai_cost_reservations SET status='submitted',submitted_at=now()
                WHERE id=:rid AND task_id=:id AND task_attempt=:attempts AND lease_owner=:lease_owner
                  AND stage_reuse_key=:key AND status='reserved' RETURNING id"""),
                {**row,"rid":rid,"key":ident.reuse_key}).scalar_one_or_none()
            if updated is None:
                return None  # Entire transaction rolls back.
            db.execute(text("""INSERT INTO ai_microbatch_items(call_id,reservation_id,job_id,batch_id,workspace_id,connection_id,post_id,ordinal)
                VALUES(:group,:rid,:job,:batch_id,:workspace_id,:connection_id,:post_id,:ordinal)"""),
                {**params,"group":group,"rid":rid,"ordinal":ordinal})
        db.commit()
        return group

def ambiguous(engine,workspace,group):
    with Session(engine) as db:
        db.execute(text("SELECT id FROM workspaces WHERE id=:w FOR UPDATE"),{"w":workspace})
        row=db.execute(text("""UPDATE ai_microbatch_calls SET status='ambiguous' WHERE id=:g AND workspace_id=:w
            AND status IN ('submitted','ambiguous') RETURNING id"""),{"g":group,"w":workspace}).scalar_one_or_none()
        if row:
            db.execute(text("""UPDATE ai_cost_reservations SET status='ambiguous' WHERE id IN
                (SELECT reservation_id FROM ai_microbatch_items WHERE call_id=:g) AND status='submitted'"""),{"g":group})
        db.commit()

def settle_shared(engine,workspace,group,provider_id,actual):
    if not re.fullmatch(r"resp_[A-Za-z0-9_-]{1,250}",provider_id):
        raise ValueError("Actual provider response ID required")
    with Session(engine) as db:
        db.execute(text("SELECT id FROM workspaces WHERE id=:w FOR UPDATE"),{"w":workspace})
        call=db.execute(text("""SELECT * FROM ai_microbatch_calls WHERE id=:g AND workspace_id=:w FOR UPDATE"""),
            {"g":group,"w":workspace}).mappings().one_or_none()
        if call is None:
            return None
        count=call["item_count"];shares=allocate(actual,count)
        actual_json=canonical(quantities(actual))
        members=db.execute(text("""SELECT reservation_id,ordinal FROM ai_microbatch_items WHERE call_id=:g ORDER BY ordinal"""),
            {"g":group}).mappings().all()
        if len(members)!=count:
            raise ValueError("Incomplete durable shared membership")
        if call["status"]=="settled":
            if call["provider_request_id"]!=provider_id or call["actual_units"]!=actual_json:
                raise ValueError("Conflicting shared receipt")
            return db.execute(text("""SELECT e.id FROM ai_microbatch_items i JOIN ai_cost_events e ON e.reservation_id=i.reservation_id
                WHERE i.call_id=:g ORDER BY i.ordinal"""),{"g":group}).scalars().all()
        w,r=_budget_rows(db,workspace,call["job_id"])
        if not w or not r:
            raise ValueError("Missing shared budget")
        events=[];reserved=Decimal(0);total=Decimal(0)
        for member,share in zip(members,shares):
            row=_lock_reservation(db,member["reservation_id"],workspace)
            if row is None or row["status"] not in ("submitted","ambiguous") or row["job_id"]!=call["job_id"]:
                raise ValueError("Shared reservation mismatch")
            units=canonical(quantities(share))
            direct,markup,charge=calculate(row["rates"],units,row["markup_eligible"])
            # The first allocation owns the true globally unique provider ID.
            # All additional events are explicitly linked allocation IDs.
            event_key=provider_id if member["ordinal"]==0 else "allocation:"+str(group)+":"+str(member["ordinal"])
            event=db.execute(text("""INSERT INTO ai_cost_events(reservation_id,task_id,provider,provider_request_id,
                units,direct_usd,markup_usd,total_usd,shared_call_id)
                VALUES(:rid,:task,:provider,:request,CAST(:units AS jsonb),:direct,:markup,:charge,:g) RETURNING id"""),
                {"rid":row["id"],"task":row["task_id"],"provider":row["provider"],"request":event_key,"units":json.dumps(units),
                 "direct":direct,"markup":markup,"charge":charge,"g":group}).scalar_one()
            events.append(event);reserved+=row["reserved_usd"];total+=charge
            db.execute(text("UPDATE ai_cost_reservations SET status='settled',finished_at=now() WHERE id=:id"),{"id":row["id"]})
        _change_counters(db,workspace,call["job_id"],-reserved,total)
        if any(_exceeds(x,delta_reserved=-reserved,delta_spent=total) for x in (w,r)):
            db.execute(text("UPDATE analysis_runs SET budget_approved=false,updated_at=now() WHERE job_id=:j"),{"j":call["job_id"]})
        db.execute(text("""UPDATE ai_microbatch_calls SET status='settled',provider_request_id=:rid,actual_units=CAST(:units AS jsonb),finished_at=now()
            WHERE id=:g"""),{"g":group,"rid":provider_id,"units":json.dumps(actual_json)})
        db.commit()
        return events

def execute_group(engine,settings,items,approval,batch,body,*,client_factory=None):
    """Returns aggregate outcome. Once latched, no automatic paid retry."""
    from .a1_worker import _defer_unspent
    from .processing_queue import renew_task
    for _,_,task in items:
        if not renew_task(engine,task["id"],task["lease_owner"],seconds=600):
            for _,_,claimed in items:
                _defer_unspent(engine,claimed)
            return "blocked"
    reservations=[];group=None
    count=len(items);workspace=items[0][2]["workspace_id"]
    try:
        for ident,_,task in items:
            rid=reserve_call(engine,ident,task["lease_owner"],price_id=approval.price_id,
                max_units={"input_tokens":math.ceil(batch.max_input_tokens/count),"cached_input_tokens":0,
                           "output_tokens":math.ceil(batch.max_output_tokens/count)})
            if rid is None:
                return "blocked"
            reservations.append(rid)
        group=latch(engine,items,reservations,approval,batch,body)
        if group is None:
            return "blocked"
    finally:
        if group is None:
            for rid in reservations:
                release_unsubmitted(engine,workspace,rid)
            for _,_,task in items:
                _defer_unspent(engine,task)
    try:
        raw=a1.send_request(settings,body,group,client_factory=client_factory)
        provider_id,units=a1.decode_usage(raw,approval)
        events=settle_shared(engine,workspace,group,provider_id,units)
        if not events or len(events)!=count:
            raise ValueError("Shared receipt unavailable")
    except Exception:
        ambiguous(engine,workspace,group)
        return "ambiguous"
    try:
        outputs=outputs_for(raw,[(i,p) for i,p,t in items])
    except (ValueError,TypeError,KeyError,AttributeError):
        outputs={}
    for (ident,prepared,task),event in zip(items,events):
        value=outputs.get(str(ident.comment_id))
        try:
            if value is not None:
                from .a1_escalation import maybe_escalate
                value,meta=maybe_escalate(engine,settings,ident,prepared,task["lease_owner"],value,client_factory=client_factory)
                if commit_result(engine,ident,task["lease_owner"],value,cost_event_id=event,escalation=meta):
                    continue
        except (ValueError,TypeError,KeyError,AttributeError):
            pass
        settle_task(engine,ident.task_id,task["lease_owner"],success=False,retryable=False)
    return "completed"

def try_group(engine,settings,first,*,client_factory=None):
    """Called after a single scoped claim. Return None for the normal single route."""
    if settings.ai_a1_microbatch_size<2:
        return None
    pair=prepare_text_stage(engine,first["id"],first["lease_owner"])
    if not pair or not eligible(pair[1]):
        return None
    ident,prepared=pair
    with Session(engine) as db:
        row=_lock_task(db,first["id"],first["lease_owner"])
        if not row:
            return None
        if db.execute(text("SELECT lane FROM analysis_batches WHERE id=:b"),{"b":row["batch_id"]}).scalar_one()!="history":
            return None
        approval=a1._approved(db,row,ident)
        batch=approval_for(db,approval) if approval else None
        if batch is None:
            return None
        candidates=db.execute(text("""SELECT t.id FROM processing_tasks t WHERE t.batch_id=:b AND t.pool='text'
            AND t.id<>:id AND t.status IN ('pending','retry') AND t.available_at<=now()
            AND NOT EXISTS(SELECT 1 FROM ai_cost_reservations r WHERE r.task_id=t.id AND r.status IN ('reserved','submitted','ambiguous','settled'))
            ORDER BY t.available_at,t.id LIMIT :limit"""),
            {"b":row["batch_id"],"id":row["id"],"limit":min(settings.ai_a1_microbatch_size,batch.max_items,8 if settings.ai_a1_escalation_enabled else 25)-1}).scalars().all()
    from .a1_worker import _defer_unspent
    items=[(ident,prepared,first)]
    for candidate in candidates:
        task=claim_task(engine,"text",workspace_id=first["workspace_id"],job_id=ident.job_id,task_id=candidate,real_only=True,lease_seconds=300)
        if task is None:
            continue
        pair=prepare_text_stage(engine,task["id"],task["lease_owner"])
        if pair is None or not eligible(pair[1]) or pair[1].context_hash!=prepared.context_hash:
            _defer_unspent(engine,task)
            continue
        items.append((*pair,task))
    if len(items)<2:
        return None
    # Reuse already paid compatible results before reserving any new call.
    from .ai_results import reuse_result
    remaining=[]
    first_reused=False
    for i,p,t in items:
        if reuse_result(engine,i,t["lease_owner"]):
            first_reused=first_reused or t["id"]==first["id"]
        else:
            remaining.append((i,p,t))
    items=remaining
    if len(items)<2:
        for _,_,task in items:
            if task["id"]!=first["id"] or first_reused:
                _defer_unspent(engine,task)
        return "reused" if first_reused else None
    try:
        body=body_for([(i,p) for i,p,t in items],approval,batch)
    except ValueError:
        for _,_,task in items:
            if task["id"]!=first["id"] or first_reused:
                _defer_unspent(engine,task)
        return "reused" if first_reused else None
    return execute_group(engine,settings,items,approval,batch,body,client_factory=client_factory)
