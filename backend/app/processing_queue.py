"""SS-046 durable task envelopes; no model calls or public mutation endpoints.

Route envelopes record delivery of comment versions, not analysis. Batch stage
envelopes exist only for analysis-owned historical batches. A production
dispatcher can route metadata without launching AI; consumers remain dormant
until SS-050/G3 orchestration and budget gates are present.
"""
from datetime import datetime,timedelta,timezone
from uuid import uuid4

from sqlalchemy import select,text
from sqlalchemy.orm import Session

from .models import CommentIngestionJob,SocialConnection,SocialComment,Workspace

POOLS=("route","text","image","gif","video","fusion")
MAX_ATTEMPTS=5
LEASE_SECONDS=120
TERMINAL_STAGES=("succeeded","reused","partial","failed","unavailable")


def enqueue_stages(db,batch_id):
    db.execute(text("""INSERT INTO processing_tasks(workspace_id,connection_id,post_id,comment_id,content_version,batch_id,pool,task_key)
        SELECT m.workspace_id,m.connection_id,m.post_id,m.comment_id,m.content_version,m.batch_id,s.stage,
               'stage:'||m.batch_id::text||':'||m.comment_id::text||':'||m.content_version::text||':'||s.stage
        FROM analysis_batch_members m JOIN analysis_batch_stages s
        ON s.batch_id=m.batch_id AND s.comment_id=m.comment_id AND s.content_version=m.content_version
        WHERE m.batch_id=:b AND s.status='pending' AND s.stage IN ('text','image','gif','video','fusion')
        ON CONFLICT(task_key) DO NOTHING"""),{"b":batch_id})


def _authorized(connection,workspace_id):
    return bool(connection and connection.workspace_id==workspace_id and connection.provider=="facebook"
        and not connection.is_demo and connection.status=="connected" and connection.encrypted_token
        and (connection.capabilities or {}).get("selected")
        and "pages_read_user_content" in (connection.granted_scopes or []))


def dispatch_outbox(engine,*,limit=100,workspace_id=None):
    """One bounded metadata-only transaction per workspace. Insert+ACK atomic."""
    limit=min(100,max(1,int(limit)))
    with Session(engine) as db:
        workspaces=db.execute(text("""SELECT workspace_id FROM outbox_events
            WHERE dispatched_at IS NULL AND available_at<=now()
              AND (CAST(:workspace AS uuid) IS NULL OR workspace_id=CAST(:workspace AS uuid))
            GROUP BY workspace_id ORDER BY min(available_at),workspace_id LIMIT 8"""),{"workspace":workspace_id}).scalars().all()
    count=0
    for wid in workspaces:
        if count>=limit:
            break
        with Session(engine) as db:
            workspace=db.scalar(select(Workspace).where(Workspace.id==wid).with_for_update(skip_locked=True))
            if workspace is None:
                continue
            events=db.execute(text("""SELECT * FROM outbox_events WHERE workspace_id=:w
                AND dispatched_at IS NULL AND available_at<=now()
                ORDER BY available_at,id LIMIT :limit FOR UPDATE SKIP LOCKED"""),
                {"w":wid,"limit":limit-count}).mappings().all()
            for event in events:
                conn=db.get(SocialConnection,event["connection_id"])
                valid=workspace.status=="active" and _authorized(conn,wid)
                db.execute(text("""INSERT INTO processing_tasks(workspace_id,connection_id,post_id,comment_id,content_version,
                    outbox_event_id,pool,task_key,status,finished_at)
                    VALUES (:workspace_id,:connection_id,:post_id,:comment_id,:content_version,:id,'route',
                    :key,:status,CASE WHEN :status='cancelled' THEN now() ELSE NULL END)
                    ON CONFLICT(task_key) DO NOTHING"""),
                    {**dict(event),"key":"event:"+str(event["id"]),"status":"pending" if valid else "cancelled"})
                db.execute(text("UPDATE outbox_events SET dispatched_at=now(),attempts=attempts+1 WHERE id=:id"),{"id":event["id"]})
                count+=1
            db.commit()
    return count


def claim_task(engine,pool,*,lease_seconds=LEASE_SECONDS,workspace_id=None,synthetic_only=False,real_only=False,job_id=None,task_id=None):
    """Internal consumers only; separate pool claim and fenced lease recovery."""
    if pool not in POOLS or not 1<=lease_seconds<=600 or (synthetic_only and real_only) or ((real_only or job_id is not None) and pool=='route'):
        raise ValueError("Invalid processing pool or lease")
    with Session(engine) as db:
        paid_guard = """AND NOT EXISTS(SELECT 1 FROM ai_cost_reservations cr WHERE cr.task_id=t.id
            AND cr.status IN ('reserved','submitted','ambiguous','settled'))""" if real_only else ""
        ident=db.execute(text("""SELECT t.id FROM processing_tasks t
            JOIN social_connections c ON c.id=t.connection_id AND c.workspace_id=t.workspace_id
            JOIN workspaces w ON w.id=t.workspace_id
            WHERE t.pool=:pool AND (CAST(:task AS uuid) IS NULL OR t.id=CAST(:task AS uuid)) AND (CAST(:workspace AS uuid) IS NULL OR t.workspace_id=CAST(:workspace AS uuid)) AND w.status='active' AND c.provider='facebook' AND NOT c.is_demo
              AND c.status='connected' AND c.encrypted_token IS NOT NULL AND c.capabilities->>'selected'='true'
              AND 'pages_read_user_content'=ANY(c.granted_scopes)
              AND ((t.status IN ('pending','retry') AND t.available_at<=now()) OR (t.status='running' AND t.lease_until<now()))
              AND (CAST(:job AS uuid) IS NULL OR EXISTS(SELECT 1 FROM analysis_batches jb WHERE jb.id=t.batch_id AND jb.job_id=CAST(:job AS uuid)))
              AND (t.batch_id IS NULL OR EXISTS(SELECT 1 FROM analysis_batches b JOIN comment_ingestion_jobs j ON j.id=b.job_id JOIN analysis_runs r ON r.job_id=j.id
                    WHERE b.id=t.batch_id AND b.status='open' AND j.execution_kind='analysis'
                      AND r.status='active' AND r.budget_approved AND (NOT :synthetic_only OR r.profile='synthetic')
                      AND (NOT :real_only OR r.profile='real')
                      AND (b.lane='fresh' OR j.status='awaiting_analysis')))
              AND (t.pool<>'fusion' OR NOT EXISTS(SELECT 1 FROM analysis_batch_stages s
                    WHERE s.batch_id=t.batch_id AND s.comment_id=t.comment_id AND s.content_version=t.content_version
                      AND s.stage<>'fusion' AND s.status NOT IN ('succeeded','reused','partial','failed','unavailable')))
            """ + paid_guard + """ ORDER BY t.available_at,t.created_at,t.id LIMIT 1 FOR UPDATE OF t SKIP LOCKED"""),{"pool":pool,"workspace":workspace_id,"synthetic_only":synthetic_only,"real_only":real_only,"job":job_id,"task":task_id}).scalar_one_or_none()
        if ident is None:
            return None
        # PostgreSQL is the single clock authority for durable leases.
        # Comparing Python host time with Neon time can create leases that are
        # already expired (or live too long) when local clocks differ.
        row=db.execute(text("""UPDATE processing_tasks SET status='running',lease_owner=:owner,
            lease_until=now()+make_interval(secs=>:seconds),attempts=attempts+1
            WHERE id=:id RETURNING *"""),
            {"id":ident,"owner":uuid4().hex,"seconds":lease_seconds}).mappings().one()
        db.commit()
        claimed=dict(row)
    if claimed['attempts']>MAX_ATTEMPTS:
        settle_task(engine,claimed['id'],claimed['lease_owner'],success=False,retryable=False)
        return None
    return claimed


def _lock_task(db,task_id,owner):
    # Workspace -> historical job -> connection -> task: same ordering as
    # cancellation and batch release; no provider calls under these locks.
    hint=db.execute(text("SELECT workspace_id,connection_id,batch_id FROM processing_tasks WHERE id=:id"),{"id":task_id}).mappings().one_or_none()
    if hint is None:
        return None
    workspace=db.scalar(select(Workspace).where(Workspace.id==hint["workspace_id"]).with_for_update())
    if workspace is None or workspace.status!="active":
        return None
    job=None
    if hint["batch_id"] is not None:
        batch=db.execute(text("SELECT job_id,lane FROM analysis_batches WHERE id=:b AND status='open'"),{"b":hint["batch_id"]}).mappings().one_or_none()
        if batch is None:
            return None
        job=db.scalar(select(CommentIngestionJob).where(CommentIngestionJob.id==batch["job_id"]).with_for_update())
        run=db.execute(text("SELECT status FROM analysis_runs WHERE job_id=:j"),{"j":batch["job_id"]}).scalar_one_or_none()
        if job is None or job.execution_kind!="analysis" or run not in ("active","paused") or (batch["lane"]=="history" and job.status!="awaiting_analysis"):
            return None
    conn=db.scalar(select(SocialConnection).where(SocialConnection.id==hint["connection_id"]).with_for_update())
    if not _authorized(conn,hint["workspace_id"]):
        return None
    row=db.execute(text("""SELECT * FROM processing_tasks
        WHERE id=:id AND status='running' AND lease_owner=:owner
          AND lease_until>now() FOR UPDATE"""),
        {"id":task_id,"owner":owner}).mappings().one_or_none()
    if row is None:
        return None
    return dict(row)


def renew_task(engine,task_id,owner,*,seconds=LEASE_SECONDS):
    if not 1<=seconds<=600:
        raise ValueError("Invalid processing lease")
    with Session(engine) as db:
        row=_lock_task(db,task_id,owner)
        if row is None:
            return False
        changed=db.execute(text("""UPDATE processing_tasks
            SET lease_until=now()+make_interval(secs=>:seconds)
            WHERE id=:id AND status='running' AND lease_owner=:owner
              AND lease_until>now()"""),
            {"id":task_id,"owner":owner,"seconds":seconds}).rowcount
        if changed != 1:
            return False
        db.commit()
        return True


def settle_task(engine,task_id,owner,*,success,writer=None,retryable=True,failure_writer=None,retry_after=0,reason=None):
    """Internal fenced completion. Stage success requires a trusted result writer
    in the same transaction and a real terminal stage state. The G3 result
    schema and SS-050 aggregator will supply the writer, not HTTP callers.
    """
    with Session(engine) as db:
        row=_lock_task(db,task_id,owner)
        if row is None:
            return False
        # A stale result must not become the current result. The future fresh
        # lane will own supersession; fail the obsolete task explicitly here.
        current=db.get(SocialComment,row["comment_id"])
        stale=(current is None or current.current_version!=row["content_version"] or current.source_status!="available")
        if stale:
            status="cancelled"
        elif success:
            if row["batch_id"] is not None:
                if writer is None:
                    raise ValueError("Stage result writer required")
                writer(db,row)
                stage=db.execute(text("""SELECT status FROM analysis_batch_stages WHERE batch_id=:batch_id
                    AND comment_id=:comment_id AND content_version=:content_version AND stage=:pool"""),row).scalar_one()
                if stage not in TERMINAL_STAGES:
                    raise ValueError("Stage result is not terminal")
                profile=db.execute(text("""SELECT r.profile FROM analysis_batches b
                    JOIN analysis_runs r ON r.job_id=b.job_id WHERE b.id=:batch_id"""),row).scalar_one()
                if profile=="real" and stage in ("succeeded","reused","partial"):
                    if not db.execute(text("""SELECT EXISTS(SELECT 1 FROM ai_stage_result_links l
                        JOIN ai_stage_results a ON a.id=l.result_id
                        WHERE l.task_id=:id AND
                          ((:stage='reused' AND l.reused AND a.outcome='succeeded') OR
                           (:stage='succeeded' AND NOT l.reused AND a.outcome='succeeded') OR
                           (:stage='partial' AND NOT l.reused AND a.outcome='partial')))"""),
                        {**row,"stage":stage}).scalar_one():
                        raise ValueError("Real stage requires a matching result receipt")
            elif writer is not None:
                writer(db,row)
            status="completed"
        else:
            status="retry" if retryable and row["attempts"]<MAX_ATTEMPTS else "dead"
        if not success and failure_writer is not None:
            failure_writer(db,row)
        if row["batch_id"] is not None and status in ("retry","dead","cancelled"):
            stage_status={"retry":"retry","dead":"failed","cancelled":"unavailable"}[status]
            db.execute(text("""UPDATE analysis_batch_stages SET status=:stage_status WHERE batch_id=:batch_id
                AND comment_id=:comment_id AND content_version=:content_version AND stage=:pool
                AND status IN ('pending','running','retry')"""),{**row,"stage_status":stage_status})
        db.execute(text("""UPDATE processing_tasks SET status=:status,lease_owner=NULL,lease_until=NULL,
            available_at=now()+make_interval(secs=>:delay),finished_at=CASE WHEN :status='retry' THEN NULL ELSE now() END,
            last_error=:error WHERE id=:id"""),
            {"id":task_id,"status":status,"delay":float(max(retry_after,min(300,2**min(row["attempts"],8)))),
             "error":None if status=="completed" else "Source changed" if stale else reason or "Processing attempt failed"})
        db.commit()
        return True
