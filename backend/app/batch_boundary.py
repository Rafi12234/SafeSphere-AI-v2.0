"""D13 historical batch boundary; no model adapter or public analysis launch.

Every transition uses the existing job lock first. Production worker claims
preparation jobs only until the real orchestration/cost/authorization gate ships.
Tests may explicitly exercise analysis claims with synthetic provider data.
Future stage writers must acquire the same job lock, validate the lease and
persist real results before terminal stage/member states. Never expose a generic
terminal-state mutation endpoint or use this scaffold as simulated real AI.
"""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from sqlalchemy import select, text
from sqlalchemy.orm import Session
from .comment_versions import sync_state
from .processing_queue import enqueue_stages
from .run_state import run_record,run_gate
from .models import CommentIngestionJob, SocialConnection, Workspace

ACTIVE_JOB_STATUSES = ("pending","running","retry","awaiting_analysis")
TERMINAL_STAGE = ("succeeded","reused","partial","failed","unavailable")
GOOD_STAGE = ("succeeded","reused")


def required_stages(snapshot):
    if snapshot.get("source_status") != "available":
        return ()
    stages = []
    message = snapshot.get("text")
    if isinstance(message,str) and message.strip():
        stages.append("text")
    attachment = snapshot.get("attachment")
    if isinstance(attachment,dict):
        kind = attachment.get("media_type")
        if kind in ("image","gif","video"):
            stages.append(kind)
        else:
            # Unknown attachment is an explicit coverage gap, not text-only success.
            stages.append("unknown_media")
    if len(stages)>1 and "fusion" not in stages:
        stages.append("fusion")
    return tuple(stages)


def insert_batch(db,job,members,now,*,lane,page_number):
    """Persist exact-version membership, reuse ownership and stage envelopes."""
    if job.execution_kind!="analysis" or len(members)>100 or lane not in ("history","fresh") or run_record(db,job.id) is None:
        raise ValueError("Invalid analysis batch state")
    batch_id=uuid4()
    scope={"w":job.workspace_id,"c":job.connection_id,"p":job.post_id}
    db.execute(text("""INSERT INTO analysis_batches(id,job_id,workspace_id,connection_id,post_id,page_number,member_count,created_at,lane)
        VALUES (:b,:j,:w,:c,:p,:n,:count,:now,:lane)"""),
        {**scope,"b":batch_id,"j":job.id,"n":page_number,"count":len(members),"now":now,"lane":lane})
    prior={r["comment_id"]:r for r in db.execute(text("""SELECT comment_id,content_version,outcome,owner_batch_id
        FROM analysis_run_current WHERE job_id=:j AND comment_id=ANY(:ids)"""),
        {"j":job.id,"ids":[m[0] for m in members]}).mappings().all()} if members else {}
    member_rows=[]
    stage_rows=[]
    owners=[]
    for comment_id,version,snapshot in members:
        old=prior.get(comment_id)
        same=old is not None and old["content_version"]==version
        stages=() if same else required_stages(snapshot)
        if same:
            outcome="reused" if old["outcome"] in ("analyzed","reused") else old["outcome"]
        else:
            outcome="pending" if stages else "unavailable"
            owners.append({**scope,"j":job.id,"b":batch_id,"id":comment_id,"v":version,"outcome":outcome})
        member_rows.append({**scope,"b":batch_id,"id":comment_id,"v":version,"outcome":outcome})
        stage_rows.extend({"b":batch_id,"id":comment_id,"v":version,"stage":stage,
                           "status":"unavailable" if stage=="unknown_media" else "pending"} for stage in stages)
    if member_rows:
        db.execute(text("""INSERT INTO analysis_batch_members(batch_id,workspace_id,connection_id,post_id,comment_id,content_version,outcome)
            VALUES (:b,:w,:c,:p,:id,:v,:outcome)"""),member_rows)
    if stage_rows:
        db.execute(text("""INSERT INTO analysis_batch_stages(batch_id,comment_id,content_version,stage,status)
            VALUES (:b,:id,:v,:stage,:status)"""),stage_rows)
    if owners:
        db.execute(text("""INSERT INTO analysis_run_current(job_id,workspace_id,connection_id,post_id,comment_id,content_version,owner_batch_id,outcome)
            VALUES (:j,:w,:c,:p,:id,:v,:b,:outcome)
            ON CONFLICT(job_id,comment_id) DO UPDATE SET content_version=excluded.content_version,
                owner_batch_id=excluded.owner_batch_id,outcome=excluded.outcome,updated_at=now()
            WHERE analysis_run_current.content_version<excluded.content_version"""),owners)
    enqueue_stages(db,batch_id)
    return batch_id


def open_batch(db,job,members,now):
    if job.status!="running":
        raise ValueError("Invalid historical fetch state")
    insert_batch(db,job,members,now,lane="history",page_number=job.pages_fetched)
    job.status="awaiting_analysis"


def advance_preparation(job, now, max_pages):
    """Existing retrieval-only behavior; never used to release an analysis batch."""
    if job.execution_kind != "preparation":
        raise ValueError("Analysis requires terminal batch barrier")
    if not job.next_cursor:
        job.status="completed"
        job.coverage="exhausted"
        job.finished_at=now
    elif job.sync_mode=="window" and job.pages_fetched>=job.page_budget:
        job.status="completed"
        job.coverage="bounded"
        job.next_cursor=None
        job.finished_at=now
    elif job.pages_fetched>=max_pages:
        job.status="failed"
        job.coverage="incomplete"
        job.last_error="Safety limit reached; ingestion incomplete"
        job.finished_at=now
    else:
        job.status="pending"
        job.available_at=now+timedelta(milliseconds=500)


def real_receipts_valid(db,ident):
    """Bare terminal states cannot close either lane of a real run."""
    return not db.execute(text("""SELECT EXISTS(
        SELECT 1 FROM analysis_batch_stages s WHERE s.batch_id=:b
          AND s.status IN ('succeeded','reused','partial')
          AND NOT EXISTS(SELECT 1 FROM ai_stage_result_links l JOIN ai_stage_results a ON a.id=l.result_id
              WHERE l.batch_id=s.batch_id AND l.comment_id=s.comment_id
                AND l.content_version=s.content_version AND l.stage=s.stage
                AND ( (l.stage='fusion' AND l.cost_event_id IS NULL
                       AND a.payload->>'derivation_kind'='deterministic_fusion'
                       AND EXISTS(SELECT 1 FROM model_registry g WHERE g.id=a.model_revision_id
                          AND g.provider='safesphere_internal' AND g.model_id='conservative_fusion'))
                    OR (l.stage<>'fusion' AND ((NOT l.reused AND l.cost_event_id IS NOT NULL)
                        OR (l.reused AND EXISTS(SELECT 1 FROM ai_stage_result_links origin
                            WHERE origin.result_id=l.result_id AND NOT origin.reused AND origin.cost_event_id IS NOT NULL)))))
                AND ((s.status='reused' AND l.reused AND a.outcome='succeeded')
                  OR (s.status='succeeded' AND NOT l.reused AND a.outcome='succeeded')
                  OR (s.status='partial' AND NOT l.reused AND a.outcome='partial'))))"""),{"b":ident}).scalar_one()


def _try_close(db, job, now, max_pages):
    if job.execution_kind!="analysis" or job.status!="awaiting_analysis" or not run_gate(db,job.id):
        return False
    batch=db.execute(text("""SELECT id,member_count FROM analysis_batches
        WHERE job_id=:j AND lane='history' AND status='open' FOR UPDATE"""),{"j":job.id}).mappings().one_or_none()
    if batch is None:
        raise ValueError("Missing open batch")
    ident=batch["id"]
    if run_record(db,job.id)["profile"]=="real" and not real_receipts_valid(db,ident):
        return False
    members=db.execute(text("""SELECT comment_id,content_version,outcome FROM analysis_batch_members
        WHERE batch_id=:b"""),{"b":ident}).mappings().all()
    stages=db.execute(text("""SELECT comment_id,content_version,status FROM analysis_batch_stages
        WHERE batch_id=:b"""),{"b":ident}).mappings().all()
    if len(members)!=batch["member_count"]:
        raise ValueError("Batch membership missing")
    grouped={}
    for stage in stages:
        grouped.setdefault((stage["comment_id"],stage["content_version"]),[]).append(stage["status"])
    partial=False
    for member in members:
        outcome=member["outcome"]
        statuses=grouped.get((member["comment_id"],member["content_version"]),[])
        if outcome=="pending" or any(s not in TERMINAL_STAGE for s in statuses):
            return False
        if outcome=="analyzed" and (not statuses or any(s not in GOOD_STAGE for s in statuses)):
            return False
        if outcome=="reused" and statuses and any(s not in GOOD_STAGE for s in statuses):
            return False
        if outcome not in ("analyzed","reused","superseded"):
            partial=True
    db.execute(text("""UPDATE analysis_run_current r SET outcome=m.outcome,updated_at=:now
        FROM analysis_batch_members m JOIN social_comments c ON c.id=m.comment_id AND c.current_version=m.content_version
        WHERE r.owner_batch_id=m.batch_id AND r.comment_id=m.comment_id AND r.content_version=m.content_version
          AND m.batch_id=:b AND m.outcome NOT IN ('pending','superseded')"""),{"b":ident,"now":now})
    job.analysis_partial=job.analysis_partial or partial
    db.execute(text("UPDATE analysis_batches SET status='closed',closed_at=:now WHERE id=:b"),
               {"b":ident,"now":now})
    if not job.next_cursor:
        job.status="failed" if job.analysis_partial else "completed"
        job.coverage="incomplete" if job.analysis_partial else "exhausted"
        job.last_error="Analysis has partial or failed outcomes" if job.analysis_partial else None
        job.finished_at=now
    elif job.pages_fetched>=max_pages:
        job.status="failed"
        job.coverage="incomplete"
        job.last_error="Historical page safety limit reached"
        job.finished_at=now
    else:
        job.status="pending"
        job.available_at=now+timedelta(milliseconds=500)
    if job.status in ("completed","failed"):
        db.execute(text("""UPDATE analysis_runs SET status=CASE WHEN monitor_enabled THEN status ELSE 'completed' END,
            updated_at=:now WHERE job_id=:j"""),{"j":job.id,"now":now})
    job.updated_at=now
    return True


def release_ready_batch(engine, job_id, *, max_pages=20000):
    """Internal boundary only. Terminal outcomes must be written by future trusted stage workers.

    Serializes with fetch/cancellation and fails closed on revoked authorization.
    No production caller until SS-050 stage execution and budget/pause gates ship.
    """
    now=datetime.now(timezone.utc)
    with Session(engine) as db:
        job=db.scalar(select(CommentIngestionJob).where(CommentIngestionJob.id==job_id).with_for_update())
        if job is None or job.execution_kind!="analysis" or job.status!="awaiting_analysis":
            return False
        connection=db.scalar(select(SocialConnection).where(SocialConnection.id==job.connection_id).with_for_update())
        workspace=db.get(Workspace,job.workspace_id)
        if (workspace is None or workspace.status!="active" or connection is None or connection.workspace_id!=job.workspace_id or connection.is_demo
                or connection.status!="connected" or not connection.encrypted_token
                or not (connection.capabilities or {}).get("selected")
                or "pages_read_user_content" not in (connection.granted_scopes or [])):
            return False
        if not _try_close(db,job,now,max_pages):
            return False
        sync_state(db,job,now)
        db.commit()
        return True
