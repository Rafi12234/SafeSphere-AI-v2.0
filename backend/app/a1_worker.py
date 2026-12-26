"""SS-017 first scoped real A1 consumer; no public run creation.

Read-only check never calls the model provider. Worker consumes only an existing
authorized real run, never synthetic or preparation tasks. No automatic retry
of a submitted, ambiguous or already-billed task; operator reconciliation needed.
"""
import argparse
import json
import logging
import threading
import time
from uuid import UUID
from types import SimpleNamespace
from sqlalchemy import text
from sqlalchemy.orm import Session
from . import local_provider
from .a1_provider import configured,key_configured,_approved,execute_claimed_text
from .processing_queue import claim_task,_lock_task
from .run_orchestrator import reconcile_run

REQUIRED_RELATIONS=(
    "SELECT job_id,profile,configuration_key,status,budget_approved FROM analysis_runs LIMIT 0",
    "SELECT id,model_id,revision,enabled FROM model_registry LIMIT 0",
    "SELECT id,model_revision_id,price_id,expires_at,revoked_at FROM ai_a1_model_approvals LIMIT 0",
    "SELECT workspace_id,connection_id,approved_by,expires_at FROM ai_text_transfer_approvals LIMIT 0",
    "SELECT id,model_revision_id,mode,rates,verified_at FROM ai_price_catalog LIMIT 0",
    "SELECT workspace_id,cap_usd,reserved_usd,spent_usd FROM ai_workspace_budgets LIMIT 0",
    "SELECT job_id,workspace_id,cap_usd,reserved_usd,spent_usd FROM ai_run_budgets LIMIT 0",
    "SELECT task_id,status,stage_reuse_key FROM ai_cost_reservations LIMIT 0",
    "SELECT task_id,reservation_id,provider_request_id FROM ai_cost_events LIMIT 0",
    "SELECT task_id,result_id,cost_event_id FROM ai_stage_result_links LIMIT 0",
    "SELECT id,provider_batch_id,status FROM ai_async_batches LIMIT 0",
    "SELECT id,provider_request_id,status FROM ai_microbatch_calls LIMIT 0",
    "SELECT job_id,approval_id FROM analysis_run_text_escalation LIMIT 0",
    "SELECT id,batch_id,pool,lease_owner,status FROM processing_tasks LIMIT 0",
)

def readiness(engine,settings):
    """Return safe, non-secret diagnostics. Does not prove remote key validity."""
    report={"provider":local_provider.selected(settings),"local_inference_configured":local_provider.enabled(settings),"key_present":key_configured(settings),"a1_enabled":settings.ai_a1_enabled,
            "transfer_switch":settings.ai_a1_data_transfer_approved,"schema_ready":False,
            "provider_verified":False}
    try:
        with engine.connect() as db:
            for statement in REQUIRED_RELATIONS:
                db.execute(text(statement))
        report["schema_ready"]=True
    except Exception:
        pass  # DB exception may include credentials. Never expose raw error.
    report["configured"]=configured(settings) and report["schema_ready"]
    return report

def _candidate(db,workspace,job,settings=None):
    # The actual lease and every approval are checked again after claim and
    # immediately before the dispatch latch. This is only a readiness filter.
    row=db.execute(text("""SELECT t.*,m.model_revision_id
        FROM processing_tasks t JOIN analysis_batches b ON b.id=t.batch_id
        JOIN analysis_runs r ON r.job_id=b.job_id
        JOIN analysis_run_models m ON m.job_id=r.job_id AND m.stage='text'
        JOIN ai_workspace_budgets w ON w.workspace_id=t.workspace_id
        JOIN ai_run_budgets rb ON rb.job_id=r.job_id AND rb.workspace_id=t.workspace_id
        WHERE t.workspace_id=:w AND b.job_id=:j AND t.pool='text' AND b.status='open'
          AND r.profile='real' AND r.status='active' AND r.budget_approved
          AND w.cap_usd>=w.spent_usd+w.reserved_usd AND rb.cap_usd>=rb.spent_usd+rb.reserved_usd
          AND ((t.status IN ('pending','retry') AND t.available_at<=now())
            OR (t.status='running' AND t.lease_until<now()))
          AND NOT EXISTS(SELECT 1 FROM ai_cost_reservations cr WHERE cr.task_id=t.id
              AND cr.status IN ('reserved','submitted','ambiguous','settled'))
        ORDER BY CASE WHEN b.lane='fresh' THEN 0 ELSE 1 END,t.available_at,t.created_at,t.id LIMIT 1"""),{"w":workspace,"j":job}).mappings().one_or_none()
    if not row:
        return None
    ident=SimpleNamespace(job_id=job,model_revision_id=row["model_revision_id"])
    return row["id"] if _approved(db,dict(row),ident,settings) is not None else None

def _defer_unspent(engine,task):
    # Configuration/context races aren't provider failures. Only refund the
    # claim attempt if no unresolved or paid reservation exists.
    with Session(engine) as db:
        row=_lock_task(db,task["id"],task["lease_owner"])
        if row is None:
            return
        db.execute(text("""UPDATE processing_tasks t SET status='retry',
            lease_owner=NULL,lease_until=NULL,available_at=now()+interval '15 seconds',
            attempts=CASE WHEN EXISTS(SELECT 1 FROM ai_cost_reservations rr
                WHERE rr.task_id=t.id AND rr.task_attempt=t.attempts) THEN attempts
                ELSE greatest(0,attempts-1) END,last_error='Awaiting approved configuration or budget'
            WHERE t.id=:id AND NOT EXISTS(SELECT 1 FROM ai_cost_reservations r
               WHERE r.task_id=t.id AND r.status IN ('reserved','submitted','ambiguous','settled'))"""),row)
        db.commit()

_TEXT_CLAIM_LOCK=threading.Lock()


def process_one_text(engine,settings,workspace,job,*,client_factory=None):
    if not configured(settings):
        return "disabled"
    # Multiple scheduler threads may consume the same stage/job. Serialize
    # only candidate selection + lease claim so each thread gets a different
    # comment; provider requests remain fully concurrent.
    with _TEXT_CLAIM_LOCK:
        with Session(engine) as db:
            ident=_candidate(db,workspace,job,settings)
        if ident is None:
            return "idle"
        task=claim_task(engine,"text",workspace_id=workspace,job_id=job,task_id=ident,real_only=True,lease_seconds=300)
    if task is None:
        return "idle"
    from .a1_async_batch import try_submit
    from .a1_microbatch import try_group
    outcome=None
    if local_provider.selected(settings)=="openai":
        outcome=try_submit(engine,settings,task,client_factory=client_factory)
        if outcome is None:
            outcome=try_group(engine,settings,task,client_factory=client_factory)
    if outcome is None:
        outcome=execute_claimed_text(engine,settings,task["id"],task["lease_owner"],client_factory=client_factory)
    if outcome in ("blocked","disabled"):
        _defer_unspent(engine,task)
    # Reconcile terminal stage results, but leave pending cost ambiguity
    # blocking the page. No synthetic receipts or invented results.
    if outcome in ("completed","reused","stale","invalid_output","unavailable","rejected"):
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
    args=parser.parse_args()
    if not args.check and (not args.workspace or not args.job):
        parser.error("Explicit --workspace and --job are required for execution")
    try:
        settings=get_settings()
        engine=get_engine()
        report=readiness(engine,settings)
    except Exception:
        raise SystemExit("A1 configuration or database unavailable; check server environment") from None
    if args.check:
        print(json.dumps(report,sort_keys=True))
        raise SystemExit(0 if report["configured"] else 1)
    if not report["configured"]:
        raise SystemExit("A1 disabled or prerequisites missing; run --check")
    logging.basicConfig(level=logging.INFO)
    log=logging.getLogger("safesphere.a1")
    while True:
        try:
            outcome=process_one_text(engine,settings,args.workspace,args.job)
        except Exception:
            # Never log a provider response, comment text, secret or DB URL.
            log.error("A1 iteration failed; inspect scoped diagnostics")
            outcome="error"
        if args.once:
            print(outcome)
            raise SystemExit(1 if outcome=="error" else 0)
        if outcome not in ("completed","reused"):
            time.sleep(5)

if __name__=="__main__":
    main()
