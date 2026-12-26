"""SS-017 internal real-run setup and scoped coordinator.

This service never approves a model, invents rates, accepts a provider secret
from a client or starts public UI execution. An operator must supply a current
authorized owner, reviewed model revision IDs, existing price/transfer approvals
and finite caps. All external calls are made by existing fenced workers.
"""
from datetime import datetime,timezone
from uuid import UUID
from sqlalchemy import text,select
from sqlalchemy.orm import Session
from .models import Workspace,SocialPost,SocialConnection,CommentIngestionJob,AuditLog
from .processing_queue import _authorized,dispatch_outbox
from .batch_boundary import ACTIVE_JOB_STATUSES
from .comment_versions import sync_state
from .run_state import lock_run,run_record
from .run_orchestrator import reconcile_run,route_fresh_batch
from .ai_costs import amount,quantities,_exceeds
from .ai_results import digest
from .ai_fusion import register_fusion_config,process_one_fusion
from . import a1_provider,a2_provider,local_provider,gemini_free_provider

STAGES=("text","image","gif","video")
POOLS=("history","fresh",*STAGES,"fusion")

def enabled_stages(settings):
    return ("text",) if gemini_free_provider.text_only(settings) else STAGES


def configured(settings):
    return bool(settings.ai_real_runs_enabled and settings.comment_ingestion_enabled
        and settings.meta_gateway_enabled and settings.outbox_dispatch_enabled
        and a1_provider.configured(settings)
        and (gemini_free_provider.text_only(settings) or a2_provider.configured(settings)))

def _owner(db,workspace,actor):
    return db.execute(text("""SELECT EXISTS(SELECT 1 FROM workspace_memberships
        WHERE workspace_id=:w AND user_id=:u AND role='owner' AND status='active')"""),
        {"w":workspace,"u":actor}).scalar_one()

def _model_config(db,workspace,connection,stage,model,settings=None):
    # Fixed table names from trusted stage, never user-controlled identifiers.
    if stage not in STAGES:
        raise ValueError("Unknown model stage")
    adapter=a1_provider if stage=="text" else a2_provider
    approvals="ai_a1_model_approvals" if stage=="text" else "ai_a2_model_approvals"
    transfers="ai_text_transfer_approvals" if stage=="text" else "ai_media_transfer_approvals"
    provider=local_provider.selected(settings)
    if provider==gemini_free_provider.PROVIDER:
        if not gemini_free_provider.model_config(db,settings,stage,model):raise ValueError("Local free trial model unavailable")
        return {"stage":stage,"model":model,"prompt":adapter.PROMPT_KEY,"policy":adapter.POLICY_KEY,"extractor":adapter.EXTRACTOR_KEY}
    mode="internal" if provider==local_provider.PROVIDER else "online"
    row=db.execute(text(f"""SELECT g.id,g.model_id,g.revision,p.markup_eligible,p.id AS price_id,p.rates,a.id AS approval_id
        FROM model_registry g JOIN {approvals} a ON a.model_revision_id=g.id
        JOIN ai_price_catalog p ON p.id=a.price_id AND p.model_revision_id=g.id
        JOIN {transfers} t ON t.workspace_id=:w AND t.connection_id=:c
          AND t.provider=g.provider AND t.policy_key=a.policy_key
        JOIN workspace_memberships wm ON wm.workspace_id=t.workspace_id AND wm.user_id=t.approved_by
        WHERE g.id=:m AND g.stage=:stage AND g.enabled AND g.provider=:provider
          AND a.prompt_key=:prompt AND a.policy_key=:policy AND a.extractor_key=:extractor
          AND p.mode=:mode AND p.currency='USD' AND p.effective_at<=now() AND p.verified_at<=now()
          AND NOT EXISTS(SELECT 1 FROM ai_price_catalog n WHERE n.model_revision_id=p.model_revision_id
            AND n.mode=p.mode AND n.effective_at<=now() AND n.verified_at<=now() AND n.effective_at>p.effective_at)
          AND a.approved_at<=now() AND a.expires_at>now() AND a.revoked_at IS NULL
          AND t.approved_at<=now() AND t.expires_at>now() AND t.revoked_at IS NULL
          AND wm.role='owner' AND wm.status='active'
        ORDER BY a.approved_at DESC,t.approved_at DESC LIMIT 1 FOR SHARE OF g,a,p,t,wm"""),
        {"w":workspace,"c":connection,"m":model,"stage":stage,"provider":provider,"mode":mode,"prompt":adapter.PROMPT_KEY,
         "policy":adapter.POLICY_KEY,"extractor":adapter.EXTRACTOR_KEY}).mappings().one_or_none()
    if row is None:
        raise ValueError("Current model, price and scoped transfer approval required")
    rates=quantities(row["rates"])
    if set(rates)!={"input_tokens","cached_input_tokens","output_tokens"} or rates["cached_input_tokens"]>rates["input_tokens"] or not local_provider.price_ok(provider,row["model_id"],row["revision"],rates,row["markup_eligible"]):
        raise ValueError("Unsupported token price contract")
    return {"stage":stage,"model":row["id"],"prompt":adapter.PROMPT_KEY,
        "policy":adapter.POLICY_KEY,"extractor":adapter.EXTRACTOR_KEY}

def _monitor_ready(db,settings,workspace,connection,post):
    return settings.meta_webhook_enabled and db.execute(text("""SELECT EXISTS(
        SELECT 1 FROM post_webhook_subscriptions WHERE workspace_id=:w AND connection_id=:c
            AND post_id=:p AND enabled)"""),{"w":workspace,"c":connection,"p":post}).scalar_one()

def start_run(engine,settings,workspace,post,actor,*,models,cap_usd,monitor=False,free_content_confirmed=False,selection=None):
    """Create one durable run; no Meta/model call and no implicit approval."""
    if not configured(settings):
        raise ValueError("Real run execution is disabled or unconfigured")
    free=local_provider.selected(settings)==gemini_free_provider.PROVIDER
    text_only = gemini_free_provider.text_only(settings)
    if text_only != (selection is not None):
        raise ValueError("Reviewed text selection does not match server mode. Refresh the page.")
    if text_only and (not selection or len(selection)>20 or len({i for i,_ in selection})!=len(selection)):
        raise ValueError("Select 1–20 distinct reviewed comments")
    if free and (not free_content_confirmed or monitor):raise ValueError("Confirm reviewed stored non-personal content; no monitoring in free trial")
    if not free and (not models or set(models)!=set(STAGES) or not all(isinstance(v,UUID) for v in models.values())):
        raise ValueError("Explicit approved text/image/GIF/video model revisions required")
    cap=amount(cap_usd)
    if (cap!=0 if free else not 0<cap<1000000000) or type(monitor) is not bool:
        raise ValueError("Finite approved run cap required")
    now=datetime.now(timezone.utc)
    with Session(engine) as db:
        ws=db.scalar(select(Workspace).where(Workspace.id==workspace).with_for_update())
        if ws is None or ws.status!="active" or not _owner(db,workspace,actor):
            raise ValueError("Active workspace owner required")
        p=db.get(SocialPost,post)
        if p is None or p.workspace_id!=workspace or p.is_demo:
            raise ValueError("Authorized real post required")
        # Lock active job before connection (same order as worker settlement).
        existing=db.execute(text("""SELECT r.job_id,r.profile,r.configuration_key,r.monitor_enabled
            FROM analysis_runs r JOIN comment_ingestion_jobs j ON j.id=r.job_id
            WHERE r.workspace_id=:w AND r.post_id=:p AND r.status IN ('active','paused')
            FOR UPDATE OF j"""),{"w":workspace,"p":post}).mappings().one_or_none()
        if not existing:
            active=db.scalar(select(CommentIngestionJob).where(CommentIngestionJob.workspace_id==workspace,
                CommentIngestionJob.post_id==post,CommentIngestionJob.status.in_(ACTIVE_JOB_STATUSES)).with_for_update())
            if active is not None:
                raise ValueError("Existing preparation or analysis owns this post")
        conn=db.scalar(select(SocialConnection).where(SocialConnection.id==p.connection_id).with_for_update())
        if not _authorized(conn,workspace) or not conn.retention_days:
            raise ValueError("Selected authorized Page and retention approval required")
        if monitor and not _monitor_ready(db,settings,workspace,conn.id,post):
            raise ValueError("Approved webhook subscription required for monitoring")
        if free:
            models=gemini_free_provider.register_models(db,settings)
            db.execute(text("INSERT INTO ai_workspace_budgets(workspace_id,cap_usd,approved_at) VALUES(:w,0,now()) ON CONFLICT(workspace_id) DO NOTHING"),{"w":workspace})
        configs=[_model_config(db,workspace,conn.id,stage,models[stage],settings) for stage in enabled_stages(settings)]
        escalation=None
        if settings.ai_a1_escalation_enabled:
            from .a1_escalation import route_for_start
            escalation=route_for_start(db,workspace,conn.id,models["text"])
            if escalation is None:
                raise ValueError("Approved stronger-model route required")
        base_config=[[x["stage"],str(x["model"]),x["prompt"],x["policy"],x["extractor"]] for x in configs]
        key=digest([base_config,str(escalation)] if escalation else base_config)
        if existing:
            if text_only:
                prior = db.execute(text("""SELECT comment_id,content_version FROM gemini_free_run_inputs
                    WHERE job_id=:job"""), {"job":existing["job_id"]}).all()
                if set(prior) != set(selection):
                    raise ValueError("A different selection is already running")
            budget=db.execute(text("SELECT cap_usd FROM ai_run_budgets WHERE job_id=:j"),
                {"j":existing["job_id"]}).scalar_one_or_none()
            if existing["profile"]=="real" and existing["configuration_key"]==key and existing["monitor_enabled"]==monitor and budget==cap:
                return existing["job_id"]
            raise ValueError("An incompatible active run owns this post")
        budget=db.execute(text("SELECT * FROM ai_workspace_budgets WHERE workspace_id=:w FOR UPDATE"),
            {"w":workspace}).mappings().one_or_none()
        if budget is None or _exceeds(budget,delta_reserved=cap):
            raise ValueError("Run cap exceeds approved available workspace budget")
        job=CommentIngestionJob(workspace_id=workspace,connection_id=conn.id,post_id=post,
            created_by=actor,execution_kind="analysis",sync_mode="history",status="pending")
        db.add(job);db.flush()
        params={"j":job.id,"w":workspace,"c":conn.id,"p":post,"key":key,"monitor":monitor,"cap":cap}
        db.execute(text("""INSERT INTO analysis_runs(job_id,workspace_id,connection_id,post_id,profile,
            configuration_key,status,monitor_enabled,budget_approved)
            VALUES(:j,:w,:c,:p,'real',:key,'active',:monitor,true)"""),params)
        db.execute(text("""INSERT INTO ai_run_budgets(job_id,workspace_id,connection_id,post_id,cap_usd,approved_at)
            VALUES(:j,:w,:c,:p,:cap,now())"""),params)
        for cfg in configs:
            db.execute(text("""INSERT INTO analysis_run_models(job_id,stage,model_revision_id,prompt_key,policy_key,extractor_key)
                VALUES(:j,:stage,:model,:prompt,:policy,:extractor)"""),{**params,**cfg})
        if escalation is not None:
            db.execute(text("INSERT INTO analysis_run_text_escalation(job_id,approval_id) VALUES(:j,:a)"),{"j":job.id,"a":escalation})
        if not text_only:
            register_fusion_config(db,job.id)
        if free:gemini_free_provider.snapshot(db,job,actor,selection)
        db.add(AuditLog(workspace_id=workspace,actor_user_id=actor,event_type="analysis.run_created",
            object_type="social_post",object_id=post,metadata_json={"job_id":str(job.id),"cap_usd":str(cap),"monitor":monitor,
                "hackathon_auto_report":getattr(settings,"safesphere_profile","advanced")=="hackathon" and local_provider.selected(settings) in ("gemini_paid","gemini_free") and not monitor}))
        sync_state(db,job,now)
        ident=job.id
        db.commit()
        return ident

def control_real_run(engine,settings,workspace,job_id,actor,action):
    """Owner-only durable control. In-flight usage remains reconcilable."""
    if action not in ("pause","resume","stop"):
        raise ValueError("Unknown control")
    now=datetime.now(timezone.utc)
    with Session(engine) as db:
        hint=db.execute(text("SELECT workspace_id FROM analysis_runs WHERE job_id=:j AND profile='real'"),{"j":job_id}).scalar_one_or_none()
        if hint!=workspace:
            raise ValueError("Run unavailable")
        job,run=lock_run(db,job_id)
        if job is None or not run or not _owner(db,workspace,actor):
            raise ValueError("Owner or run unavailable")
        if action=="stop" and run["status"]=="stopped":
            return "stopped"
        if run["status"] not in ("active","paused"):
            raise ValueError("Run is no longer active")
        if action=="resume":
            if not configured(settings) or not run["budget_approved"]:
                raise ValueError("Approved configuration and budget required")
            for row in db.execute(text("""SELECT stage,model_revision_id FROM analysis_run_models
                WHERE job_id=:j AND stage IN ('text','image','gif','video')"""),{"j":job_id}).mappings():
                _model_config(db,workspace,job.connection_id,row["stage"],row["model_revision_id"],settings)
            status="active"
        elif action=="pause":
            status="paused"
        else:
            status="stopped"
            params={"j":job_id,"w":workspace,"p":job.post_id,"c":job.connection_id,"now":now}
            if run["monitor_enabled"]:
                db.execute(text("""UPDATE post_webhook_subscriptions SET enabled=false,updated_at=:now
                    WHERE workspace_id=:w AND post_id=:p AND connection_id=:c"""),params)
                db.execute(text("""UPDATE webhook_events SET status='cancelled',lease_owner=NULL,lease_until=NULL,finished_at=:now
                    WHERE workspace_id=:w AND post_id=:p AND connection_id=:c AND status IN ('pending','retry','running')"""),params)
            db.execute(text("""UPDATE processing_tasks SET status='cancelled',lease_owner=NULL,lease_until=NULL,finished_at=:now,
                last_error='Run stopped' WHERE batch_id IN (SELECT id FROM analysis_batches WHERE job_id=:j)
                AND status IN ('pending','retry','running')"""),params)
            db.execute(text("UPDATE analysis_batches SET status='cancelled',closed_at=:now WHERE job_id=:j AND status='open'"),params)
            if job.status in ACTIVE_JOB_STATUSES:
                job.status="cancelled";job.lease_owner=job.lease_until=None
                job.next_cursor=None;job.coverage="incomplete";job.last_error="Run stopped"
                job.finished_at=job.updated_at=now
                sync_state(db,job,now)
        db.execute(text("""UPDATE analysis_runs SET status=:status,updated_at=:now,
            monitor_enabled=CASE WHEN :status='stopped' THEN false ELSE monitor_enabled END,
            budget_approved=CASE WHEN :status='stopped' THEN false ELSE budget_approved END WHERE job_id=:j"""),
            {"j":job_id,"status":status,"now":now})
        db.add(AuditLog(workspace_id=workspace,actor_user_id=actor,event_type="analysis.run_"+action,
            object_type="social_post",object_id=job.post_id,metadata_json={"job_id":str(job_id)}))
        db.commit()
        return status

def _run_ready(db,settings,workspace,job_id):
    job,run=lock_run(db,job_id)
    if job is None or job.workspace_id!=workspace or not run or run["profile"]!="real" or run["status"]!="active" or not run["budget_approved"]:
        return False
    rows=db.execute(text("""SELECT stage,model_revision_id FROM analysis_run_models
        WHERE job_id=:j AND stage IN ('text','image','gif','video')"""),{"j":job_id}).all()
    models=dict(rows)
    if set(models)!=set(enabled_stages(settings)):
        return False
    try:
        for stage,model in models.items():
            _model_config(db,workspace,job.connection_id,stage,model,settings)
    except ValueError:
        return False
    budget=db.execute(text("""SELECT w.cap_usd AS wcap,w.reserved_usd+w.spent_usd AS wused,
        r.cap_usd AS rcap,r.reserved_usd+r.spent_usd AS rused FROM ai_workspace_budgets w
        JOIN ai_run_budgets r ON r.workspace_id=w.workspace_id WHERE w.workspace_id=:w AND r.job_id=:j"""),
        {"w":workspace,"j":job_id}).mappings().one_or_none()
    return bool(budget and budget["wused"]<=budget["wcap"] and budget["rused"]<=budget["rcap"])

def process_one(engine,settings,workspace,job_id,pool,*,client_factory=None):
    """One scoped unit in one independent pool; never claims synthetic work."""
    if gemini_free_provider.text_only(settings) and pool not in ("text","history"):
        return "disabled"
    if pool not in POOLS:
        raise ValueError("Unknown pool")
    if not configured(settings):
        return "disabled"
    if pool in STAGES and local_provider.selected(settings)==gemini_free_provider.PROVIDER:
        from .gemini_project_scheduler import project_pool_status
        if project_pool_status(engine,settings)["available"]<=0:
            return "idle"
    with Session(engine) as db:
        if not _run_ready(db,settings,workspace,job_id):
            return "blocked"
        run=run_record(db,job_id)
        monitor=run["monitor_enabled"] and _monitor_ready(db,settings,workspace,run["connection_id"],run["post_id"])
    # Resolve persisted terminal work before claiming more history.
    reconcile_run(engine,job_id)
    if pool=="history":
        if local_provider.selected(settings)==gemini_free_provider.PROVIDER:
            return gemini_free_provider.stored_page(engine,workspace,job_id)
        from .ingestion_worker import process_one_page
        return "fetched" if process_one_page(engine,settings,allow_analysis=True,real_only=True,
            workspace_id=workspace,job_id=job_id) else "idle"
    if pool=="fresh":
        if not monitor:
            return "disabled"
        from .webhook_worker import process_one_event
        hydrated=process_one_event(engine,settings,allow_analysis=True,
            scope=(workspace,run["connection_id"],run["post_id"]))
        dispatch_outbox(engine,limit=100,workspace_id=workspace)
        return "routed" if route_fresh_batch(engine,job_id) else "hydrated" if hydrated else "idle"
    if pool=="text":
        from .a1_worker import process_one_text
        return process_one_text(engine,settings,workspace,job_id,client_factory=client_factory)
    if pool=="fusion":
        return process_one_fusion(engine,workspace,job_id)
    from .a2_worker import process_one_media_stage
    return process_one_media_stage(engine,settings,workspace,job_id,pool,client_factory=client_factory)

def main():
    import argparse,logging,time
    from .config import get_settings
    from .db import get_engine
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest="action",required=True)
    start=sub.add_parser("start")
    start.add_argument("--workspace",type=UUID,required=True)
    start.add_argument("--post",type=UUID,required=True)
    start.add_argument("--owner",type=UUID,required=True)
    for stage in STAGES:
        start.add_argument("--"+stage+"-model",type=UUID,required=True)
    start.add_argument("--cap-usd",required=True)
    start.add_argument("--monitor",action="store_true")
    start.add_argument("--confirm",required=True)
    worker=sub.add_parser("worker")
    worker.add_argument("--workspace",type=UUID,required=True)
    worker.add_argument("--job",type=UUID,required=True)
    worker.add_argument("--pool",choices=POOLS,required=True)
    worker.add_argument("--once",action="store_true")
    args=parser.parse_args()
    try:
        settings=get_settings();engine=get_engine()
        if args.action=="start":
            if args.confirm!="START APPROVED REAL ANALYSIS":
                raise ValueError("Exact operator confirmation required")
            models={stage:getattr(args,stage+"_model") for stage in STAGES}
            print(start_run(engine,settings,args.workspace,args.post,args.owner,models=models,
                cap_usd=args.cap_usd,monitor=args.monitor))
            return
        if not configured(settings):
            raise ValueError("Real run configuration not enabled")
    except Exception:
        raise SystemExit("Real run unavailable: verify approved configuration, schema, authorization and budget") from None
    logging.basicConfig(level=logging.INFO)
    log=logging.getLogger("safesphere.real_run")
    while True:
        try:
            result=process_one(engine,settings,args.workspace,args.job,args.pool)
        except Exception:
            log.error("Scoped worker iteration failed; inspect authorized diagnostics")
            result="error"
        if args.once:
            print(result)
            raise SystemExit(1 if result=="error" else 0)
        if result not in ("completed","reused","fetched","routed"):
            time.sleep(5)

if __name__=="__main__":
    main()
