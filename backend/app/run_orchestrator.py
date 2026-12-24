"""SS-050 internal sequential historical + bounded fresh orchestration.

No production model or synthetic worker entry point. Tests explicitly inject a
synthetic adapter, which writes receipts, never findings or provider charges.
"""
from datetime import datetime,timezone
from sqlalchemy import text
from sqlalchemy.orm import Session
from .batch_boundary import insert_batch,_try_close,TERMINAL_STAGE,GOOD_STAGE,real_receipts_valid
from .comment_versions import sync_state
from .processing_queue import claim_task,settle_task
from .run_state import lock_run,run_gate


def route_fresh_batch(engine,job_id):
    """Materialize up to 100 current version events in an independent lane.

    Each route ACK and batch membership are committed atomically. Historical
    cursor/lease/status are not modified. Already-owned versions are reused.
    """
    now=datetime.now(timezone.utc)
    with Session(engine) as db:
        job,run=lock_run(db,job_id)
        if job is None or not run or not run["monitor_enabled"] or not run_gate(db,job_id):
            return 0
        if db.execute(text("SELECT EXISTS(SELECT 1 FROM analysis_batches WHERE job_id=:j AND lane='fresh' AND status='open')"),{"j":job_id}).scalar_one():
            return 0
        rows=db.execute(text("""SELECT t.id,t.comment_id,t.content_version,v.snapshot,
                  c.current_version,c.source_status,r.content_version AS owned_version
            FROM processing_tasks t JOIN comment_versions v ON v.comment_id=t.comment_id AND v.version=t.content_version
            JOIN social_comments c ON c.id=t.comment_id
            LEFT JOIN analysis_run_current r ON r.job_id=:j AND r.comment_id=t.comment_id
            JOIN outbox_events e ON e.id=t.outbox_event_id
            WHERE t.workspace_id=:w AND t.connection_id=:c AND t.post_id=:p AND t.pool='route'
              AND t.status IN ('pending','retry') AND t.available_at<=now() AND e.created_at>=:created
            ORDER BY t.available_at,t.id LIMIT 100 FOR UPDATE OF t SKIP LOCKED"""),
            {"j":job_id,"w":job.workspace_id,"c":job.connection_id,"p":job.post_id,"created":run["created_at"]}).mappings().all()
        members=[]
        acknowledgments=[]
        for row in rows:
            current=row["content_version"]==row["current_version"] and row["source_status"]=="available"
            if current and row["owned_version"]!=row["content_version"]:
                members.append((row["comment_id"],row["content_version"],row["snapshot"]))
            acknowledgments.append({"id":row["id"],"status":"completed" if current else "cancelled"})
        if members:
            page=db.execute(text("SELECT coalesce(max(page_number),0)+1 FROM analysis_batches WHERE job_id=:j AND lane='fresh'"),{"j":job_id}).scalar_one()
            insert_batch(db,job,members,now,lane="fresh",page_number=page)
        if acknowledgments:
            db.execute(text("""UPDATE processing_tasks SET status=:status,finished_at=now(),lease_owner=NULL,lease_until=NULL
                WHERE id=:id AND status IN ('pending','retry')"""),acknowledgments)
        db.commit()
        return len(members)


def _member_outcome(statuses):
    if not statuses or any(s not in TERMINAL_STAGE for s in statuses):
        return None
    if all(s in GOOD_STAGE for s in statuses):
        return "reused" if all(s=="reused" for s in statuses) else "analyzed"
    if all(s=="failed" for s in statuses):
        return "failed"
    if all(s=="unavailable" for s in statuses):
        return "unavailable"
    return "partial"


def _aggregate(db,job,run,batch_id,now):
    members=db.execute(text("""SELECT m.comment_id,m.content_version,m.outcome,c.current_version,c.source_status,
        r.content_version AS owned_version,r.outcome AS owned_outcome,r.owner_batch_id,
        EXISTS(SELECT 1 FROM outbox_events e WHERE e.comment_id=m.comment_id AND e.content_version=c.current_version
            AND e.workspace_id=m.workspace_id AND e.connection_id=m.connection_id AND e.post_id=m.post_id
            AND e.created_at>=:created) AS replacement_event
        FROM analysis_batch_members m JOIN social_comments c ON c.id=m.comment_id
        LEFT JOIN analysis_run_current r ON r.job_id=:j AND r.comment_id=m.comment_id
        WHERE m.batch_id=:b"""),{"j":job.id,"b":batch_id,"created":run["created_at"]}).mappings().all()
    stages=db.execute(text("SELECT comment_id,content_version,status FROM analysis_batch_stages WHERE batch_id=:b"),
        {"b":batch_id}).mappings().all()
    grouped={}
    for s in stages:
        grouped.setdefault((s["comment_id"],s["content_version"]),[]).append(s["status"])
    for m in members:
        if m["outcome"]!="pending":
            continue
        key=(m["comment_id"],m["content_version"])
        args={"b":batch_id,"id":key[0],"v":key[1],"now":now}
        if m["current_version"]!=m["content_version"] or m["source_status"]!="available":
            replacement=(m["owned_version"]==m["current_version"] and m["owned_version"]!=m["content_version"]) or (run["monitor_enabled"] and m["replacement_event"])
            outcome="superseded" if replacement and m["source_status"]=="available" else "unavailable"
            db.execute(text("""UPDATE processing_tasks SET status='cancelled',lease_owner=NULL,lease_until=NULL,finished_at=:now,last_error='Source version superseded'
                WHERE batch_id=:b AND comment_id=:id AND content_version=:v AND status IN ('pending','retry','running')"""),args)
            db.execute(text("""UPDATE analysis_batch_stages SET status='unavailable' WHERE batch_id=:b AND comment_id=:id
                AND content_version=:v AND status IN ('pending','running','retry')"""),args)
        else:
            statuses=grouped.get(key,[])
            if not statuses and m["owned_version"]==m["content_version"] and m["owner_batch_id"]!=batch_id:
                previous=m["owned_outcome"]
                outcome="reused" if previous in ("analyzed","reused") else previous if previous in ("partial","failed","unavailable") else None
            else:
                outcome=_member_outcome(statuses)
        if outcome is None:
            continue
        db.execute(text("""UPDATE analysis_batch_members SET outcome=:outcome WHERE batch_id=:b AND comment_id=:id
            AND content_version=:v AND outcome='pending'"""),{**args,"outcome":outcome})
        if outcome!="superseded":
            db.execute(text("""UPDATE analysis_run_current r SET outcome=:outcome,updated_at=:now
                FROM social_comments c WHERE r.job_id=:j AND r.owner_batch_id=:b AND r.comment_id=:id
                  AND r.content_version=:v AND c.id=r.comment_id AND c.current_version=r.content_version"""),
                {**args,"outcome":outcome,"j":job.id})


def reconcile_run(engine,job_id):
    """Aggregate durable stage outcomes and release eligible lane barriers."""
    now=datetime.now(timezone.utc)
    with Session(engine) as db:
        job,run=lock_run(db,job_id)
        if job is None or not run or not run_gate(db,job_id):
            return 0
        batches=db.execute(text("""SELECT id,lane FROM analysis_batches WHERE job_id=:j AND status='open'
            ORDER BY CASE WHEN lane='fresh' THEN 0 ELSE 1 END FOR UPDATE"""),{"j":job_id}).mappings().all()
        closed=0
        for batch in batches:
            ident=batch["id"]
            if run['profile']=='real' and not real_receipts_valid(db,ident):
                continue
            _aggregate(db,job,run,ident,now)
            if batch["lane"]=="history":
                if _try_close(db,job,now,20000):
                    sync_state(db,job,now)
                    closed+=1
            else:
                counts=db.execute(text("""SELECT count(*) FILTER(WHERE outcome='pending') AS pending,
                    count(*) FILTER(WHERE outcome IN ('partial','failed','unavailable')) AS partial
                    FROM analysis_batch_members WHERE batch_id=:b"""),{"b":ident}).mappings().one()
                pending_stage=db.execute(text("""SELECT EXISTS(SELECT 1 FROM analysis_batch_stages
                    WHERE batch_id=:b AND status IN ('pending','running','retry'))"""),{"b":ident}).scalar_one()
                if counts["pending"]==0 and not pending_stage:
                    db.execute(text("UPDATE analysis_batches SET status='closed',closed_at=:now WHERE id=:b"),{"now":now,"b":ident})
                    if counts["partial"]:
                        db.execute(text("UPDATE analysis_runs SET fresh_partial=true,updated_at=:now WHERE job_id=:j"),{"j":job_id,"now":now})
                    closed+=1
        db.commit()
        return closed


def process_synthetic_stage(engine,pool,adapter,*,workspace_id):
    """Explicit test-only adapter. Receipts are not model analysis results."""
    if pool=="route":
        raise ValueError("Synthetic stage adapter cannot route events")
    task=claim_task(engine,pool,workspace_id=workspace_id,synthetic_only=True)
    if task is None:
        return False
    with Session(engine) as db:
        run=db.execute(text("""SELECT r.job_id,r.profile,r.status,r.budget_approved,v.snapshot
            FROM analysis_batches b JOIN analysis_runs r ON r.job_id=b.job_id
            JOIN comment_versions v ON v.comment_id=:comment_id AND v.version=:content_version
            WHERE b.id=:batch_id"""),task).mappings().one_or_none()
    if run is None or run["profile"]!="synthetic":
        raise ValueError("Synthetic adapter requires synthetic run")
    if run["status"]!="active" or not run["budget_approved"]:
        settle_task(engine,task["id"],task["lease_owner"],success=False)
        return True
    try:
        outcome=adapter(pool,run["snapshot"])
        if outcome not in TERMINAL_STAGE:
            raise ValueError("Invalid synthetic stage outcome")
    except Exception:
        settle_task(engine,task["id"],task["lease_owner"],success=False)
    else:
        def writer(db,row):
            db.execute(text("""INSERT INTO analysis_stage_receipts(batch_id,comment_id,content_version,stage,adapter_kind,outcome)
                VALUES(:batch_id,:comment_id,:content_version,:pool,'synthetic',:outcome)
                ON CONFLICT(batch_id,comment_id,content_version,stage) DO NOTHING"""),{**row,"outcome":outcome})
            db.execute(text("""UPDATE analysis_batch_stages SET status=:outcome WHERE batch_id=:batch_id
                AND comment_id=:comment_id AND content_version=:content_version AND stage=:pool"""),{**row,"outcome":outcome})
        settle_task(engine,task["id"],task["lease_owner"],success=True,writer=writer)
    reconcile_run(engine,run["job_id"])
    return True
