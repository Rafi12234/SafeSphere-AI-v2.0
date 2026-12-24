"""SS-016 historical asynchronous provider batch.

Provider submission and file upload are durable one-way latches. Unconfirmed
network writes require reconciliation, never automatic duplicate upload/create.
Polling and metering survive worker restart and stopped/edited source versions.
Fresh lane remains independent. A provider batch never advances historical
fetch until each real task has a terminal verified outcome.
"""
from dataclasses import dataclass
from hashlib import sha256
from types import SimpleNamespace
from uuid import uuid4
import json
from sqlalchemy import text
from sqlalchemy.orm import Session
from . import a1_provider as a1
from .a1_microbatch import eligible
from .a1_batch_transport import Transport,jsonl,parse_files,usage_for,TERMINAL
from .ai_text import prepare_text_stage,load_text_input
from .ai_results import _identity,reuse_result,commit_result
from .ai_costs import (_current_input,_budget_rows,_exceeds,_lock_reservation,_change_counters,
    quantities,reserve_call,release_unsubmitted,settle_usage,mark_ambiguous)
from .processing_queue import claim_task,_lock_task,settle_task
from .run_orchestrator import reconcile_run
from decimal import Decimal

@dataclass(frozen=True)
class AsyncApproval:
    id:object
    price_id:object
    max_items:int

def approved(db,task,ident,online):
    row=db.execute(text("""SELECT a.id,a.price_id,a.max_items,p.rates FROM ai_a1_async_batch_approvals a
        JOIN ai_price_catalog p ON p.id=a.price_id AND p.model_revision_id=:model AND p.mode='batch'
        JOIN social_connections c ON c.id=:connection_id AND c.workspace_id=:workspace_id
        WHERE a.approval_id=:approval AND a.transfer_id=:transfer
          AND c.retention_days>=3
          AND a.approved_at<=now() AND a.expires_at>now() AND a.revoked_at IS NULL
          AND p.effective_at<=now() AND p.verified_at<=now() AND p.currency='USD'
          AND NOT EXISTS(SELECT 1 FROM ai_price_catalog n WHERE n.model_revision_id=p.model_revision_id
            AND n.mode='batch' AND n.effective_at<=now() AND n.verified_at<=now() AND n.effective_at>p.effective_at)
        ORDER BY a.approved_at DESC LIMIT 1 FOR SHARE OF a,p"""),
        {**task,"model":ident.model_revision_id,"approval":online.approval_id,"transfer":online.transfer_id}).mappings().one_or_none()
    if not row:
        return None
    rates=quantities(row["rates"])
    if set(rates)!={"input_tokens","cached_input_tokens","output_tokens"} or rates["cached_input_tokens"]>rates["input_tokens"]:
        return None
    return AsyncApproval(row["id"],row["price_id"],row["max_items"])

def configured(settings):
    return a1.configured(settings) and settings.ai_a1_async_batch_transfer_approved and settings.ai_a1_async_batch_size>=2

def _validate(db,items,online,approval):
    rows=[]
    for ident,_,task,rid in items:
        row=_lock_task(db,ident.task_id,task["lease_owner"])
        if not row or _identity(db,row,ident.input_hash,ident.context_hash)!=ident or not _current_input(db,row,ident):
            return None
        if a1._approved(db,row,ident)!=online or approved(db,row,ident,online)!=approval:
            return None
        if not db.execute(text("""SELECT EXISTS(SELECT 1 FROM ai_cost_reservations WHERE id=:rid
            AND task_id=:id AND task_attempt=:attempts AND lease_owner=:lease_owner
            AND stage_reuse_key=:key AND price_id=:price AND status='reserved')"""),
            {**row,"rid":rid,"key":ident.reuse_key,"price":approval.price_id}).scalar_one():
            return None
        rows.append(row)
    first=rows[0]
    if any(tuple(r[k] for k in ("batch_id","workspace_id","connection_id","post_id"))!=tuple(first[k] for k in ("batch_id","workspace_id","connection_id","post_id")) for r in rows):
        raise ValueError("Mixed async scope")
    if db.execute(text("SELECT lane FROM analysis_batches WHERE id=:b"),{"b":first["batch_id"]}).scalar_one()!="history":
        return None
    w,r=_budget_rows(db,first["workspace_id"],items[0][0].job_id)
    return rows if w and r and not any(_exceeds(x) for x in (w,r)) else None

def register(engine,items,online,approval,body):
    with Session(engine) as db:
        rows=_validate(db,items,online,approval)
        if not rows:
            return None
        p={**rows[0],"job":items[0][0].job_id,"approval":approval.id,"count":len(items),"hash":sha256(body).hexdigest()}
        if db.execute(text("SELECT EXISTS(SELECT 1 FROM ai_async_batches WHERE batch_id=:batch_id AND status NOT IN ('done','cleanup'))"),p).scalar_one():
            return None
        group=db.execute(text("""INSERT INTO ai_async_batches(job_id,batch_id,workspace_id,connection_id,post_id,approval_id,
            status,input_hash,item_count) VALUES(:job,:batch_id,:workspace_id,:connection_id,:post_id,:approval,'uploading',:hash,:count)
            RETURNING id"""),p).scalar_one()
        for _,_,_,rid in items:
            db.execute(text("""INSERT INTO ai_async_batch_items(group_id,reservation_id,job_id,batch_id,workspace_id,connection_id,post_id)
                VALUES(:g,:rid,:job,:batch_id,:workspace_id,:connection_id,:post_id)"""),{**p,"g":group,"rid":rid})
        db.commit()
        return group

def upload_record(engine,w,group,remote):
    with Session(engine) as db:
        result=db.execute(text("""UPDATE ai_async_batches SET status='uploaded',input_file_id=:file,updated_at=now()
            WHERE id=:g AND workspace_id=:w AND status='uploading' RETURNING id"""),{"file":remote,"g":group,"w":w}).scalar_one_or_none()
        db.commit()
        return bool(result)

def dispatch(engine,w,group,items,online,approval):
    with Session(engine) as db:
        rows=_validate(db,items,online,approval)
        if not rows:
            return False
        row=db.execute(text("""UPDATE ai_async_batches SET status='creating',updated_at=now() WHERE id=:g
            AND workspace_id=:w AND status='uploaded' AND approval_id=:a RETURNING id"""),
            {"g":group,"w":w,"a":approval.id}).scalar_one_or_none()
        if row is None:
            return False
        for (_,_,_,rid),task in zip(items,rows):
            changed=db.execute(text("""UPDATE ai_cost_reservations SET status='submitted',submitted_at=now()
                WHERE id=:rid AND task_id=:id AND status='reserved' RETURNING id"""),{**task,"rid":rid}).scalar_one_or_none()
            if not changed:
                return False
            # The durable reservation excludes reclaims while a remote job is
            # running; final polling renews only the same original attempt.
            db.execute(text("UPDATE processing_tasks SET lease_until=now()+interval '26 hours' WHERE id=:id"),task)
        db.commit()
        return True

def remote_record(engine,w,group,raw):
    with Session(engine) as db:
        result=db.execute(text("""UPDATE ai_async_batches SET status='submitted',provider_batch_id=:remote,
            provider_status=:status,next_poll_at=now()+interval '30 seconds',updated_at=now()
            WHERE id=:g AND workspace_id=:w AND status IN ('creating','review') AND provider_batch_id IS NULL
              AND input_file_id=:file RETURNING id"""),
            {"g":group,"w":w,"remote":raw["id"],"status":raw["status"],"file":raw["input_file_id"]}).scalar_one_or_none()
        db.commit()
        return bool(result)

def review(engine,w,group):
    with Session(engine) as db:
        db.execute(text("""UPDATE ai_async_batches SET status='review',poll_owner=NULL,poll_until=NULL,updated_at=now()
            WHERE id=:g AND workspace_id=:w AND status NOT IN ('done','cleanup')"""),{"g":group,"w":w})
        db.commit()

def try_submit(engine,settings,first,*,client_factory=None):
    if not configured(settings):
        return None
    pair=prepare_text_stage(engine,first["id"],first["lease_owner"])
    if not pair or not eligible(pair[1]):
        return None
    ident,prepared=pair
    with Session(engine) as db:
        task=_lock_task(db,first["id"],first["lease_owner"])
        if not task:
            return None
        if db.execute(text("SELECT lane FROM analysis_batches WHERE id=:b"),{"b":task["batch_id"]}).scalar_one()!="history":
            return None
        if db.execute(text("SELECT EXISTS(SELECT 1 FROM ai_async_batches WHERE batch_id=:b AND status NOT IN ('done','cleanup'))"),{"b":task["batch_id"]}).scalar_one():
            return None
        online=a1._approved(db,task,ident)
        approval=approved(db,task,ident,online) if online else None
        if approval is None:
            return None
        candidates=db.execute(text("""SELECT id FROM processing_tasks t WHERE t.batch_id=:b AND t.id<>:id
            AND pool='text' AND status IN ('pending','retry') AND available_at<=now()
            AND NOT EXISTS(SELECT 1 FROM ai_cost_reservations r WHERE r.task_id=t.id AND r.status IN ('reserved','submitted','ambiguous','settled'))
            ORDER BY available_at,id LIMIT :limit"""),{"b":task["batch_id"],"id":task["id"],
            "limit":min(approval.max_items,settings.ai_a1_async_batch_size,8 if settings.ai_a1_escalation_enabled else 100)-1}).scalars().all()
    from .a1_worker import _defer_unspent
    items=[(ident,prepared,first)]
    for candidate in candidates:
        t=claim_task(engine,"text",workspace_id=first["workspace_id"],job_id=ident.job_id,task_id=candidate,real_only=True,lease_seconds=600)
        if not t:
            continue
        pair=prepare_text_stage(engine,t["id"],t["lease_owner"])
        if not pair or not eligible(pair[1]):
            _defer_unspent(engine,t)
            continue
        items.append((*pair,t))
    if len(items)<2:
        return None
    remaining=[];first_reused=False
    for i,p,t in items:
        if reuse_result(engine,i,t["lease_owner"]):
            first_reused=first_reused or t["id"]==first["id"]
        else:
            remaining.append((i,p,t))
    items=remaining
    if len(items)<2:
        for _,_,t in items:
            if t["id"]!=first["id"] or first_reused:
                _defer_unspent(engine,t)
        return "reused" if first_reused else None
    w=first["workspace_id"];group=None;reserved=[]
    try:
        for i,p,t in items:
            # Same model but verified mode=batch price.
            rid=reserve_call(engine,i,t["lease_owner"],price_id=approval.price_id,
                max_units={"input_tokens":online.max_input_tokens,"cached_input_tokens":0,"output_tokens":online.max_output_tokens})
            if rid is None:
                return "blocked"
            reserved.append((i,p,t,rid))
        body=jsonl([(i,p,rid) for i,p,t,rid in reserved],online)
        group=register(engine,reserved,online,approval,body)
        if group is None:
            return "blocked"
    finally:
        if group is None:
            for _,_,_,rid in reserved:
                release_unsubmitted(engine,w,rid)
            for _,_,t in items:
                _defer_unspent(engine,t)
    transport=Transport(settings,client_factory)
    try:
        remote_file=transport.upload(group,body)
        if not upload_record(engine,w,group,remote_file):
            raise ValueError("File receipt fence lost")
        if not dispatch(engine,w,group,reserved,online,approval):
            # No create latch was committed; safe to release reservations and
            # delete only the exact known upload. On failure keep review.
            for _,_,t,rid in reserved:
                release_unsubmitted(engine,w,rid)
                _defer_unspent(engine,t)
            with Session(engine) as db:
                db.execute(text("UPDATE ai_async_batches SET status='cleanup',next_poll_at=now() WHERE id=:g AND workspace_id=:w AND status='uploaded'"),{"g":group,"w":w})
                db.commit()
            return "blocked"
        raw=transport.create(group,remote_file)
        if not remote_record(engine,w,group,raw):
            raise ValueError("Remote receipt fence lost")
    except Exception:
        review(engine,w,group)
        return "ambiguous"
    return "submitted"

def claim_poll(engine,workspace=None,job=None):
    owner=uuid4().hex
    with Session(engine) as db:
        row=db.execute(text("""SELECT id FROM ai_async_batches WHERE status IN ('submitted','cleanup')
            AND next_poll_at<=now() AND (poll_until IS NULL OR poll_until<now())
            AND (CAST(:w AS uuid) IS NULL OR workspace_id=CAST(:w AS uuid))
            AND (CAST(:j AS uuid) IS NULL OR job_id=CAST(:j AS uuid))
            ORDER BY next_poll_at,id LIMIT 1 FOR UPDATE SKIP LOCKED"""),{"w":workspace,"j":job}).scalar_one_or_none()
        if not row:
            return None
        result=db.execute(text("""UPDATE ai_async_batches SET poll_owner=:owner,poll_until=now()+interval '10 minutes'
            WHERE id=:id RETURNING *"""),{"id":row,"owner":owner}).mappings().one()
        db.commit()
        return dict(result)

def _finish_poll(engine,g,status,delay=30,**extra):
    # Only fixed columns; no remote input becomes an identifier.
    params={"id":g["id"],"owner":g["poll_owner"],"status":status,"delay":delay,
        "provider_status":extra.get("provider_status",g["provider_status"]),
        "output":extra.get("output_file_id",g["output_file_id"]),"error":extra.get("error_file_id",g["error_file_id"])}
    with Session(engine) as db:
        db.execute(text("""UPDATE ai_async_batches SET status=:status,provider_status=:provider_status,
            output_file_id=:output,error_file_id=:error,poll_owner=NULL,poll_until=NULL,
            next_poll_at=now()+make_interval(secs=>:delay),updated_at=now() WHERE id=:id AND poll_owner=:owner"""),params)
        db.commit()

def _members(engine,g):
    with Session(engine) as db:
        return [dict(r) for r in db.execute(text("""SELECT i.*,r.task_id,r.task_attempt,r.lease_owner,r.stage_reuse_key,
            r.status AS reservation_status,r.comment_id,r.content_version,r.price_id,m.model_id
            FROM ai_async_batch_items i JOIN ai_cost_reservations r ON r.id=i.reservation_id
            JOIN ai_price_catalog p ON p.id=r.price_id JOIN model_registry m ON m.id=p.model_revision_id
            WHERE i.group_id=:g AND i.workspace_id=:w ORDER BY i.reservation_id"""),{"g":g["id"],"w":g["workspace_id"]}).mappings()]

def _item(engine,g,row,status):
    with Session(engine) as db:
        db.execute(text("""UPDATE ai_async_batch_items SET status=:status WHERE group_id=:g AND reservation_id=:rid
            AND EXISTS(SELECT 1 FROM ai_async_batches b WHERE b.id=:g AND b.poll_owner=:owner)"""),
            {"status":status,"g":g["id"],"rid":row["reservation_id"],"owner":g["poll_owner"]})
        db.commit()

def _renew_completion(engine,g,row):
    with Session(engine) as db:
        db.execute(text("SELECT id FROM workspaces WHERE id=:w FOR UPDATE"),{"w":g["workspace_id"]})
        guard=db.execute(text("""SELECT EXISTS(SELECT 1 FROM ai_async_batches WHERE id=:g AND poll_owner=:owner
            AND poll_until>now())"""),{"g":g["id"],"owner":g["poll_owner"]}).scalar_one()
        if not guard:
            return None
        changed=db.execute(text("""UPDATE processing_tasks SET lease_until=now()+interval '300 seconds'
            WHERE id=:id AND workspace_id=:w AND status='running' AND attempts=:attempt AND lease_owner=:owner
            RETURNING id"""),{"id":row["task_id"],"w":g["workspace_id"],"attempt":row["task_attempt"],"owner":row["lease_owner"]}).scalar_one_or_none()
        if not changed:
            return None
        task=_lock_task(db,row["task_id"],row["lease_owner"])
        if not task:
            return None
        prepared=load_text_input(db,task,lock=True)
        ident=_identity(db,task,prepared.input_hash,prepared.context_hash,completion=True) if prepared else None
        db.commit()
        return (ident,prepared) if ident and ident.reuse_key==row["stage_reuse_key"] else None

def _release_expired(engine,g,row):
    # Official batch_expired error with no response means not executed.
    # Release only this exact reservation; other missing/error rows hold spend.
    with Session(engine) as db:
        r=_lock_reservation(db,row["reservation_id"],g["workspace_id"])
        if not r:
            return False
        if r["status"]=="released":
            return True
        if r["status"] not in ("submitted","ambiguous"):
            return False
        _budget_rows(db,g["workspace_id"],r["job_id"])
        _change_counters(db,g["workspace_id"],r["job_id"],-r["reserved_usd"],Decimal(0))
        db.execute(text("UPDATE ai_cost_reservations SET status='released',finished_at=now() WHERE id=:id"),{"id":r["id"]})
        # Fenced retry; ordinary claim limit still applies.
        db.execute(text("""UPDATE processing_tasks SET status='retry',lease_owner=NULL,lease_until=NULL,
            available_at=now()+interval '5 seconds',last_error='Provider batch item expired'
            WHERE id=:id AND status='running' AND attempts=:attempt AND lease_owner=:owner"""),
            {"id":r["task_id"],"attempt":r["task_attempt"],"owner":r["lease_owner"]})
        db.commit()
        return True

def _complete_item(engine,settings,g,row,record,provider_status,*,client_factory=None):
    if record is None:
        mark_ambiguous(engine,g["workspace_id"],row["reservation_id"])
        return "ambiguous"
    envelope=record.get("response")
    if envelope is None and (record.get("error") or {}).get("code")=="batch_expired" and provider_status=="expired":
        return "retry" if _release_expired(engine,g,row) else "ambiguous"
    if not isinstance(envelope,dict) or not isinstance(envelope.get("body"),dict):
        mark_ambiguous(engine,g["workspace_id"],row["reservation_id"])
        return "ambiguous"
    raw=envelope["body"]
    try:
        rid,units=usage_for(raw,SimpleNamespace(model_id=row["model_id"]))
        event=settle_usage(engine,g["workspace_id"],row["reservation_id"],provider_request_id=rid,actual_units=units)
        if not event:
            raise ValueError("Unconfirmed usage")
    except Exception:
        mark_ambiguous(engine,g["workspace_id"],row["reservation_id"])
        return "ambiguous"
    pair=_renew_completion(engine,g,row)
    if pair is None:
        with Session(engine) as db:
            linked=db.execute(text("SELECT EXISTS(SELECT 1 FROM ai_stage_result_links WHERE task_id=:id AND cost_event_id=:event)"),
                {"id":row["task_id"],"event":event}).scalar_one()
        if linked:
            return "completed"
        settle_task(engine,row["task_id"],row["lease_owner"],success=False,retryable=False)
        return "stale"
    ident,prepared=pair
    try:
        if envelope.get("status_code")==200:
            output=a1.decode_output(raw,ident,prepared)
            from .a1_escalation import maybe_escalate
            output,meta=maybe_escalate(engine,settings,ident,prepared,row["lease_owner"],output,client_factory=client_factory)
            if commit_result(engine,ident,row["lease_owner"],output,cost_event_id=event,escalation=meta):
                return "completed"
    except (ValueError,TypeError,KeyError,AttributeError):
        pass
    settle_task(engine,row["task_id"],row["lease_owner"],success=False,retryable=False)
    return "failed"

def _cleanup(engine,g,transport):
    ids={g[k] for k in ("input_file_id","output_file_id","error_file_id") if g[k]}
    try:
        if all(transport.delete(ident) for ident in ids):
            _finish_poll(engine,g,"done",0)
            return "done"
    except Exception:
        pass
    _finish_poll(engine,g,"cleanup",120)
    return "cleanup"

def poll_one(engine,settings,workspace=None,job=None,*,client_factory=None):
    # Revocation prevents new sends, but previously incurred spend and file
    # cleanup still need reconciliation. Do not require active run/budget.
    if not a1.key_configured(settings):
        return "disabled"
    g=claim_poll(engine,workspace,job)
    if g is None:
        return "idle"
    transport=Transport(settings,client_factory)
    if g["status"]=="cleanup":
        return _cleanup(engine,g,transport)
    try:
        raw=transport.retrieve(g["id"],g["input_file_id"],g["provider_batch_id"])
        if raw["status"] not in TERMINAL:
            with Session(engine) as db:
                cancel=db.execute(text("""SELECT (r.status='stopped' OR aa.revoked_at IS NOT NULL OR ta.revoked_at IS NOT NULL
                    OR aa.expires_at<=now() OR ta.expires_at<=now() OR c.status<>'connected'
                    OR ma.revoked_at IS NOT NULL OR ma.expires_at<=now() OR wm.role<>'owner' OR wm.status<>'active'
                    OR c.capabilities->>'selected' IS DISTINCT FROM 'true')
                    FROM ai_async_batches b JOIN analysis_runs r ON r.job_id=b.job_id
                    JOIN ai_a1_async_batch_approvals aa ON aa.id=b.approval_id
                    JOIN ai_text_transfer_approvals ta ON ta.id=aa.transfer_id
                    JOIN ai_a1_model_approvals ma ON ma.id=aa.approval_id
                    JOIN workspace_memberships wm ON wm.workspace_id=ta.workspace_id AND wm.user_id=ta.approved_by
                    JOIN social_connections c ON c.id=b.connection_id WHERE b.id=:g"""),{"g":g["id"]}).scalar_one()
                if cancel and not g["cancel_requested_at"]:
                    db.execute(text("UPDATE ai_async_batches SET cancel_requested_at=now() WHERE id=:g AND poll_owner=:owner"),
                        {"g":g["id"],"owner":g["poll_owner"]})
                    db.commit()
                    raw=transport.cancel(g["id"],g["input_file_id"],g["provider_batch_id"])
            if raw["status"] not in TERMINAL:
                _finish_poll(engine,g,"submitted",60,provider_status=raw["status"])
                return "waiting"
        # Persist exact file IDs before processing; crash can resume by GET.
        g.update(provider_status=raw["status"],output_file_id=raw.get("output_file_id"),error_file_id=raw.get("error_file_id"))
        rows=_members(engine,g)
        if len(rows)!=g["item_count"]:
            raise ValueError("Async membership mismatch")
        records=parse_files([transport.content(g[k]) for k in ("output_file_id","error_file_id") if g[k]],
            {str(r["reservation_id"]) for r in rows})
        needs_review=False
        for row in rows:
            status=row["status"] if row["status"] not in ("pending","ambiguous") else _complete_item(engine,settings,g,row,records.get(str(row["reservation_id"])),raw["status"],client_factory=client_factory)
            _item(engine,g,row,status)
            needs_review=needs_review or status=="ambiguous"
        _finish_poll(engine,g,"review" if needs_review else "cleanup",0,provider_status=g["provider_status"],
            output_file_id=g["output_file_id"],error_file_id=g["error_file_id"])
        reconcile_run(engine,g["job_id"])
        return "review" if needs_review else "completed"
    except Exception:
        _finish_poll(engine,g,"submitted",120)
        return "retry"

def adopt(engine,settings,workspace,group,remote_id,*,client_factory=None):
    # Explicit operator recovery for lost create response; no new paid call.
    with Session(engine) as db:
        g=db.execute(text("""SELECT * FROM ai_async_batches WHERE id=:g AND workspace_id=:w
            AND status IN ('creating','review') AND input_file_id IS NOT NULL AND provider_batch_id IS NULL
            AND EXISTS(SELECT 1 FROM ai_async_batch_items i JOIN ai_cost_reservations r ON r.id=i.reservation_id
                WHERE i.group_id=ai_async_batches.id AND r.status='submitted')"""),{"g":group,"w":workspace}).mappings().one_or_none()
        if not g:
            return False
    remote=Transport(settings,client_factory).retrieve(group,g["input_file_id"],remote_id)
    return remote_record(engine,workspace,group,remote)

def main():
    import argparse,time
    from uuid import UUID
    from .config import get_settings
    from .db import get_engine
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace",type=UUID,required=True)
    parser.add_argument("--job",type=UUID)
    parser.add_argument("--once",action="store_true")
    parser.add_argument("--adopt-group",type=UUID)
    parser.add_argument("--provider-batch")
    args=parser.parse_args();settings=get_settings();engine=get_engine()
    if args.adopt_group:
        if not args.provider_batch or not adopt(engine,settings,args.workspace,args.adopt_group,args.provider_batch):
            raise SystemExit("Exact submitted batch recovery failed")
        return
    while True:
        result=poll_one(engine,settings,args.workspace,args.job)
        if args.once:
            print(result);return
        if result not in ("completed","done"):
            time.sleep(5)

if __name__=="__main__":
    main()
