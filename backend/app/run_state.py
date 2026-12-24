"""Internal run ownership and gates. No public launch or real-money approval."""
from datetime import datetime,timezone
from sqlalchemy import select,text
from sqlalchemy.orm import Session
from .models import CommentIngestionJob,Workspace,SocialConnection
from .comment_versions import sync_state

def run_record(db,job_id):
    return db.execute(text("SELECT * FROM analysis_runs WHERE job_id=:j"),{"j":job_id}).mappings().one_or_none()

def run_gate(db,job_id):
    row=run_record(db,job_id)
    return bool(row and row["status"]=="active" and row["budget_approved"])

def owns_post(db,workspace,post_id):
    return db.execute(text("""SELECT EXISTS(SELECT 1 FROM analysis_runs
        WHERE workspace_id=:w AND post_id=:p AND status IN ('active','paused'))"""),
        {"w":workspace,"p":post_id}).scalar_one()

def register_synthetic_run(db,job,*,configuration_key,monitor_enabled=False,budget_approved=False):
    """Internal test contract, never exposed to HTTP or a deployed worker."""
    if job.execution_kind!="analysis" or job.status!="pending" or len(configuration_key)!=64:
        raise ValueError("Invalid synthetic run")
    db.execute(text("""INSERT INTO analysis_runs(job_id,workspace_id,connection_id,post_id,profile,configuration_key,
        status,monitor_enabled,budget_approved) VALUES(:j,:w,:c,:p,'synthetic',:key,'active',:monitor,:budget)"""),
        {"j":job.id,"w":job.workspace_id,"c":job.connection_id,"p":job.post_id,"key":configuration_key,
         "monitor":monitor_enabled,"budget":budget_approved})

def lock_run(db,job_id):
    hint=db.execute(text("SELECT workspace_id FROM analysis_runs WHERE job_id=:j"),{"j":job_id}).scalar_one_or_none()
    if hint is None:
        return None,None
    workspace=db.scalar(select(Workspace).where(Workspace.id==hint).with_for_update())
    job=db.scalar(select(CommentIngestionJob).where(CommentIngestionJob.id==job_id).with_for_update())
    if workspace is None or workspace.status!="active" or job is None or job.execution_kind!="analysis":
        return None,None
    conn=db.scalar(select(SocialConnection).where(SocialConnection.id==job.connection_id).with_for_update())
    if (conn is None or conn.workspace_id!=job.workspace_id or conn.is_demo or conn.provider!="facebook"
        or conn.status!="connected" or not conn.encrypted_token or not (conn.capabilities or {}).get("selected")
        or "pages_read_user_content" not in (conn.granted_scopes or [])):
        return None,None
    return job,run_record(db,job_id)

def control_run(engine,job_id,action):
    """Internal synthetic controls; real approval must use G3 budget ledger."""
    if action not in ("pause","resume","stop","block_budget","approve_test_budget"):
        raise ValueError("Invalid run control")
    now=datetime.now(timezone.utc)
    with Session(engine) as db:
        job,run=lock_run(db,job_id)
        if job is None or run is None or run["profile"]!="synthetic" or run["status"] not in ("active","paused"):
            return False
        if action=="stop":
            db.execute(text("UPDATE post_webhook_subscriptions SET enabled=false WHERE post_id=:p AND workspace_id=:w"),{"p":job.post_id,"w":job.workspace_id})
            db.execute(text("""UPDATE webhook_events SET status='cancelled',lease_owner=NULL,lease_until=NULL
                WHERE post_id=:p AND workspace_id=:w AND status IN ('pending','retry','running')"""),{"p":job.post_id,"w":job.workspace_id})
            db.execute(text("UPDATE analysis_runs SET status='stopped',monitor_enabled=false,budget_approved=false,updated_at=:now WHERE job_id=:j"),{"j":job_id,"now":now})
            db.execute(text("""UPDATE processing_tasks SET status='cancelled',lease_owner=NULL,lease_until=NULL,finished_at=:now,
                last_error='Run stopped' WHERE batch_id IN (SELECT id FROM analysis_batches WHERE job_id=:j)
                AND status IN ('pending','retry','running')"""),{"j":job_id,"now":now})
            db.execute(text("UPDATE analysis_batches SET status='cancelled',closed_at=:now WHERE job_id=:j AND status='open'"),{"j":job_id,"now":now})
            if job.status in ("pending","running","retry","awaiting_analysis"):
                job.status="cancelled"
                job.lease_owner=job.lease_until=None
                job.next_cursor=None
                job.coverage="incomplete"
                job.last_error="Run stopped"
                job.finished_at=job.updated_at=now
                sync_state(db,job,now)
        elif action in ("pause","resume"):
            db.execute(text("UPDATE analysis_runs SET status=:status,updated_at=:now WHERE job_id=:j"),
                {"j":job_id,"now":now,"status":"paused" if action=="pause" else "active"})
        else:
            db.execute(text("UPDATE analysis_runs SET budget_approved=:approved,updated_at=:now WHERE job_id=:j"),
                {"j":job_id,"now":now,"approved":action=="approve_test_budget"})
        db.commit()
        return True
