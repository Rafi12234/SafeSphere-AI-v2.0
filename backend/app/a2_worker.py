"""Scoped A2 media and local fusion consumer. No automatic public launch."""
import argparse
import json
import logging
import threading
import time
from types import SimpleNamespace
from uuid import UUID
from sqlalchemy import text
from sqlalchemy.orm import Session
from .a2_provider import STAGES,configured,_approved,execute_claimed_media
from .a1_worker import _defer_unspent,readiness as a1_readiness
from .ai_media_input import load_source
from .ai_fusion import process_one_fusion
from .processing_queue import claim_task,settle_task
from .run_orchestrator import reconcile_run

RELATIONS=(
    "SELECT id,model_revision_id,max_image_tokens_per_frame,expires_at FROM ai_a2_model_approvals LIMIT 0",
    "SELECT workspace_id,connection_id,approved_by,expires_at FROM ai_media_transfer_approvals LIMIT 0",
    "SELECT id,asset_id,content_version,capture_status,retention_until FROM comment_media LIMIT 0",
)

_MEDIA_CLAIM_LOCK=threading.Lock()

def readiness(engine,settings):
    report=a1_readiness(engine,settings)
    report["a2_enabled"]=settings.ai_a2_enabled
    report["media_transfer_switch"]=settings.ai_a2_data_transfer_approved
    report["decoder_isolation_switch"]=settings.ai_a2_decoder_isolation_approved
    report["media_schema_ready"]=False
    try:
        with engine.connect() as db:
            for statement in RELATIONS:
                db.execute(text(statement))
        report["media_schema_ready"]=True
    except Exception:
        pass
    report["a2_configured"]=configured(settings) and report["schema_ready"] and report["media_schema_ready"]
    return report

def candidate(db,workspace,job,pool,settings=None):
    # Let the capture worker finish before claiming visual inference. Never
    # waste inference attempts waiting for an active capture lease.
    row=db.execute(text("""SELECT t.*,m.model_revision_id,cm.capture_status,
          (cm.retention_until IS NOT NULL AND cm.retention_until<=now()) AS expired
        FROM processing_tasks t JOIN analysis_batches b ON b.id=t.batch_id
        JOIN analysis_runs r ON r.job_id=b.job_id
        JOIN analysis_run_models m ON m.job_id=r.job_id AND m.stage=t.pool
        JOIN ai_workspace_budgets w ON w.workspace_id=t.workspace_id
        JOIN ai_run_budgets rb ON rb.job_id=r.job_id AND rb.workspace_id=t.workspace_id
        LEFT JOIN comment_media cm ON cm.comment_id=t.comment_id AND cm.content_version=t.content_version
          AND cm.workspace_id=t.workspace_id AND cm.connection_id=t.connection_id AND cm.post_id=t.post_id
        WHERE t.workspace_id=:w AND b.job_id=:j AND t.pool=:pool AND b.status='open'
          AND r.profile='real' AND r.status='active' AND r.budget_approved
          AND w.cap_usd>=w.spent_usd+w.reserved_usd AND rb.cap_usd>=rb.spent_usd+rb.reserved_usd
          AND ((t.status IN ('pending','retry') AND t.available_at<=now())
              OR (t.status='running' AND t.lease_until<now()))
          AND (cm.id IS NULL OR cm.capture_status NOT IN ('pending','running','retry')
              OR (cm.retention_until IS NOT NULL AND cm.retention_until<=now()))
          AND NOT EXISTS(SELECT 1 FROM ai_cost_reservations cr WHERE cr.task_id=t.id
              AND cr.status IN ('reserved','submitted','ambiguous','settled'))
        ORDER BY t.available_at,t.created_at,t.id LIMIT 1"""),{"w":workspace,"j":job,"pool":pool}).mappings().one_or_none()
    if row is None:
        return None
    ident=SimpleNamespace(job_id=job,model_revision_id=row["model_revision_id"])
    if _approved(db,dict(row),ident,settings) is None:
        return None
    return row["id"]

def process_one_media_stage(engine,settings,workspace,job,pool,*,client_factory=None,storage_factory=None):
    if pool not in STAGES:
        raise ValueError("Invalid media pool")
    if not configured(settings):
        return "disabled"
    # Repeated workers for one modality must claim distinct comments. The lock
    # covers only the short candidate+lease operation, never decoding or Gemini.
    with _MEDIA_CLAIM_LOCK:
        with Session(engine) as db:
            ident=candidate(db,workspace,job,pool,settings)
        if ident is None:
            return "idle"
        task=claim_task(engine,pool,workspace_id=workspace,job_id=job,task_id=ident,real_only=True,lease_seconds=600)
    if task is None:
        return "idle"
    outcome=execute_claimed_media(engine,settings,task["id"],task["lease_owner"],
        client_factory=client_factory,storage_factory=storage_factory)
    if outcome in ("blocked","disabled"):
        _defer_unspent(engine,task)
    if outcome not in ("ambiguous","blocked","disabled"):
        reconcile_run(engine,job)
    return outcome

def main():
    from .config import get_settings
    from .db import get_engine
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check",action="store_true")
    parser.add_argument("--once",action="store_true")
    parser.add_argument("--workspace",type=UUID)
    parser.add_argument("--job",type=UUID)
    parser.add_argument("--pool",choices=(*STAGES,"fusion"))
    args=parser.parse_args()
    if not args.check and not (args.workspace and args.job and args.pool):
        parser.error("Explicit workspace, job and pool required")
    try:
        settings=get_settings()
        engine=get_engine()
        report=readiness(engine,settings)
    except Exception:
        raise SystemExit("A2 database or configuration unavailable") from None
    if args.check:
        print(json.dumps(report,sort_keys=True))
        raise SystemExit(0 if report["a2_configured"] else 1)
    if not report["a2_configured"]:
        raise SystemExit("A2 disabled or prerequisites missing; run --check")
    logging.basicConfig(level=logging.INFO)
    log=logging.getLogger("safesphere.a2")
    while True:
        try:
            if args.pool=="fusion":
                outcome=process_one_fusion(engine,args.workspace,args.job)
            else:
                outcome=process_one_media_stage(engine,settings,args.workspace,args.job,args.pool)
        except Exception:
            log.error("A2 iteration failed; inspect scoped diagnostics")
            outcome="error"
        if args.once:
            print(outcome)
            raise SystemExit(1 if outcome=="error" else 0)
        if outcome not in ("completed","reused"):
            time.sleep(5)

if __name__=="__main__":
    main()
