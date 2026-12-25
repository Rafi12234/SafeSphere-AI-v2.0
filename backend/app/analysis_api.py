"""SS-017/018 authorized real launch, controls and exact-version results."""
from typing import Annotated,Literal
from uuid import UUID
from fastapi import APIRouter,Depends,HTTPException,Request
from pydantic import BaseModel,ConfigDict,Field
from sqlalchemy import text
from sqlalchemy.orm import Session
from .db import get_db,get_engine
from .config import get_settings
from .facebook import _workspace_context,_require_origin
from .ingestion import _authorized_posts
from . import real_run
from .ai_results import current_results
from .progress_statistics import post_progress

router=APIRouter(prefix="/analysis",tags=["real-analysis"])
SessionDep=Annotated[Session,Depends(get_db)]

def default_models(settings):
    try:
        return {stage:UUID(getattr(settings,"ai_default_"+stage+"_model_revision")) for stage in real_run.STAGES}
    except (ValueError,TypeError,AttributeError):
        return None

def launch_ready(db,settings,workspace,connection,actor):
    if not settings.ai_public_launch_enabled or not settings.ai_real_scheduler_enabled or not real_run.configured(settings):
        return False
    models=default_models(settings)
    if not models or not connection.retention_days or not real_run._owner(db,workspace,actor):
        return False
    try:
        for stage,model in models.items():
            real_run._model_config(db,workspace,connection.id,stage,model,settings)
    except ValueError:
        return False
    return db.execute(text("""SELECT EXISTS(SELECT 1 FROM ai_workspace_budgets WHERE workspace_id=:w
        AND cap_usd>spent_usd+reserved_usd)"""),{"w":workspace}).scalar_one()

class TextSelection(BaseModel):
    model_config=ConfigDict(extra="forbid")
    comment_id: UUID
    content_version: int=Field(strict=True,gt=0,le=2**63-1)


class StartInput(BaseModel):
    selection: list[TextSelection] | None = Field(default=None,min_length=1,max_length=20)
    model_config=ConfigDict(extra="forbid",strict=True)
    free_content_confirmed:bool=False
    cap_usd:str=Field(min_length=1,max_length=25,pattern=r"^[0-9]+(?:\.[0-9]{1,12})?$")
    monitor:bool=False

class ControlInput(BaseModel):
    model_config=ConfigDict(extra="forbid")
    action:Literal["pause","resume","stop"]

@router.get("/posts/{post_id}/readiness")
def readiness(post_id:UUID,request:Request,db:SessionDep):
    actor,w=_workspace_context(request,db)
    conn,posts=_authorized_posts(db,w,[post_id])
    settings=get_settings()
    free=settings.ai_real_provider=="gemini_free"
    ready=(real_run.configured(settings) and bool(conn.retention_days) and real_run._owner(db,w,actor)) if free else launch_ready(db,settings,w,conn,actor)
    can_manage=real_run._owner(db,w,actor)
    monitor=not free and ready and real_run._monitor_ready(db,settings,w,conn.id,post_id)
    return {"text_only":real_run.gemini_free_provider.text_only(settings),"ready":ready,"can_manage":can_manage,"monitor_available":monitor,"free_trial":free,
        "message":None if ready else "Real analysis requires approved server configuration and workspace budget."}

@router.post("/posts/{post_id}/start",status_code=202)
def start(post_id:UUID,payload:StartInput,request:Request,db:SessionDep):
    actor,w=_workspace_context(request,db)
    conn,_=_authorized_posts(db,w,[post_id])
    settings=get_settings()
    if not real_run._owner(db,w,actor):
        raise HTTPException(403,"Workspace owner required")
    free=settings.ai_real_provider=="gemini_free"
    if free:_require_origin(request,settings)
    if not (real_run.configured(settings) and bool(conn.retention_days) if free else launch_ready(db,settings,w,conn,actor)):
        raise HTTPException(409,"Real analysis prerequisites are not approved")
    models=default_models(settings)
    # Release read locks before the independent write transaction.
    db.rollback()
    try:
        job=real_run.start_run(get_engine(),settings,w,post_id,actor,models=models,cap_usd=payload.cap_usd,monitor=payload.monitor,free_content_confirmed=payload.free_content_confirmed,
            selection=[(item.comment_id,item.content_version) for item in payload.selection] if payload.selection is not None else None)
    except ValueError as exc:
        raise HTTPException(409,str(exc)) from None
    return {"job_id":str(job),"status":"queued"}

def scoped_run(db,w,job_id):
    run=db.execute(text("""SELECT * FROM analysis_runs WHERE job_id=:j AND workspace_id=:w AND profile='real'"""),
        {"j":job_id,"w":w}).mappings().one_or_none()
    if run is None:
        raise HTTPException(404,"Real analysis run not found")
    conn,posts=_authorized_posts(db,w,[run["post_id"]])
    if conn.id!=run["connection_id"]:
        raise HTTPException(404,"Real analysis run not found")
    return run,conn,posts[0]

@router.post("/runs/{job_id}/control")
def control(job_id:UUID,payload:ControlInput,request:Request,db:SessionDep):
    actor,w=_workspace_context(request,db)
    scoped_run(db,w,job_id)
    if not real_run._owner(db,w,actor):
        raise HTTPException(403,"Workspace owner required")
    db.rollback()
    try:
        status=real_run.control_real_run(get_engine(),get_settings(),w,job_id,actor,payload.action)
    except ValueError as exc:
        raise HTTPException(409,str(exc)) from None
    return {"job_id":str(job_id),"status":status}

@router.get("/runs/{job_id}")
def run_status(job_id:UUID,request:Request,db:SessionDep):
    actor,w=_workspace_context(request,db)
    run,conn,post=scoped_run(db,w,job_id)
    budget=db.execute(text("""SELECT cap_usd,reserved_usd,spent_usd FROM ai_run_budgets WHERE job_id=:j AND workspace_id=:w"""),
        {"j":job_id,"w":w}).mappings().one_or_none()
    progress=post_progress(db,w,conn.id,[post])[post.id]["analysis"]
    # post_progress is intentionally latest-run only. Never mislabel a prior run.
    if not progress or progress["job_id"]!=str(job_id):
        progress=None
    from .hackathon_report_worker import status as report_status
    draft_reports=report_status(db,w,job_id) if get_settings().safesphere_profile=="hackathon" else None
    settings=get_settings()
    free_trial=bool(db.execute(text("SELECT EXISTS(SELECT 1 FROM gemini_free_run_consents WHERE job_id=:j)"),{"j":job_id}).scalar_one())
    worker_status=None
    if settings.safesphere_profile=="hackathon" and settings.ai_real_scheduler_enabled:
        worker_status=db.execute(text("""SELECT CASE
            WHEN updated_at<=now()-interval '90 seconds' THEN 'offline'
            ELSE state END
            FROM ops_worker_heartbeats WHERE worker='hackathon_scheduler'
            ORDER BY updated_at DESC LIMIT 1""")).scalar_one_or_none() or "offline"
    free_hold=None
    if free_trial:
        failure=db.execute(text("""SELECT t.last_error FROM processing_tasks t
            JOIN analysis_batches b ON b.id=t.batch_id WHERE b.job_id=:j AND b.workspace_id=:w
              AND t.status='dead' AND t.last_error LIKE 'Gemini %' ORDER BY t.finished_at DESC LIMIT 1"""),
            {"j":job_id,"w":w}).scalar_one_or_none()
        if failure:
            free_hold=failure+". Check configuration and start a new run for failed comments."
    if free_trial and run["status"]=="active":
        from .hackathon_scheduler import free_quota_ready,cooldown
        until=cooldown(db)
        ambiguous=db.execute(text("""SELECT EXISTS(SELECT 1 FROM ai_cost_reservations r
            JOIN ai_price_catalog p ON p.id=r.price_id JOIN model_registry m ON m.id=p.model_revision_id
            WHERE m.provider='gemini_free' AND r.status='ambiguous')""")).scalar_one()
        inflight=db.execute(text("""SELECT EXISTS(SELECT 1 FROM ai_cost_reservations r
            JOIN ai_price_catalog p ON p.id=r.price_id JOIN model_registry m ON m.id=p.model_revision_id
            WHERE m.provider='gemini_free' AND r.status='submitted')""")).scalar_one()
        latest=db.execute(text("""SELECT max(r.submitted_at) FROM ai_cost_reservations r
            JOIN ai_price_catalog p ON p.id=r.price_id JOIN model_registry m ON m.id=p.model_revision_id
            WHERE m.provider='gemini_free'""")).scalar_one()
        if until:
            free_hold="Gemini quota cooldown until "+until.isoformat()
        elif ambiguous:
            free_hold="Gemini has an unconfirmed request. Further calls are safely paused until it is reconciled."
        elif inflight:
            free_hold="A Gemini request is still in progress. The next request waits for its response."
        elif latest and latest > db.execute(text("SELECT now()-make_interval(secs=>:seconds)"),
                {"seconds":max(12,settings.gemini_paid_min_interval_seconds)}).scalar_one():
            free_hold=f"Waiting for Gemini request pacing (minimum {max(12,settings.gemini_paid_min_interval_seconds)} seconds between starts)."
        elif not free_quota_ready(get_engine(),settings):
            free_hold="Local daily free-call limit reached"
    return {"job_id":str(job_id),"status":run["status"],"progress":progress,"free_trial":free_trial,"free_hold":free_hold,
        "worker_status":worker_status,
        "budget":{k:str(v) for k,v in budget.items()} if budget else None,"can_manage":real_run._owner(db,w,actor),
        "draft_reports":draft_reports}

@router.get("/runs/{job_id}/comments/{comment_id}")
def comment_results(job_id:UUID,comment_id:UUID,request:Request,db:SessionDep):
    _,w=_workspace_context(request,db)
    run,conn,post=scoped_run(db,w,job_id)
    row=db.execute(text("""SELECT c.current_version,c.source_status,cur.content_version AS result_version,cur.outcome
        FROM social_comments c LEFT JOIN analysis_run_current cur ON cur.comment_id=c.id AND cur.job_id=:j
        WHERE c.id=:id AND c.workspace_id=:w AND c.connection_id=:c AND c.post_id=:p AND NOT c.is_demo"""),
        {"j":job_id,"id":comment_id,"w":w,"c":conn.id,"p":post.id}).mappings().one_or_none()
    if row is None:
        raise HTTPException(404,"Comment not found")
    results=current_results(db,w,conn.id,post.id,job_id,comment_id)
    excluded = row["result_version"] is None and db.execute(text("""SELECT EXISTS(
        SELECT 1 FROM gemini_free_run_consents f WHERE f.job_id=:j AND NOT EXISTS(
            SELECT 1 FROM gemini_free_run_inputs i WHERE i.job_id=f.job_id AND i.comment_id=:id))"""),
        {"j":job_id,"id":comment_id}).scalar_one()
    outcome="unavailable" if row["source_status"]!="available" else "excluded" if excluded else "pending" if row["result_version"] is None else (
        "stale" if row["result_version"]!=row["current_version"] or (not results and row["outcome"] in ("analyzed","reused","partial")) else row["outcome"])
    return {"comment_id":str(comment_id),"content_version":row["current_version"],"outcome":outcome,"results":results}
