"""One local sequential scheduler. Advanced per-pool workers remain unchanged."""
import time,logging,sqlite3,threading
from pathlib import Path
from sqlalchemy import text
from sqlalchemy.orm import Session
from .real_run import POOLS,STAGES,configured,process_one,enabled_stages
from .real_scheduler import run_page

# No provider call while an earlier submission has unknown cost/outcome.
def provider_ready(engine,seconds):
    with Session(engine) as db:
        return db.execute(text("""SELECT NOT EXISTS(
            SELECT 1 FROM ai_cost_reservations r JOIN ai_price_catalog p ON p.id=r.price_id
            JOIN model_registry m ON m.id=p.model_revision_id WHERE m.provider IN ('gemini_paid','gemini_free')
            AND (r.status IN ('submitted','ambiguous') OR r.submitted_at>now()-make_interval(secs=>:seconds))
            )"""),{"seconds":seconds}).scalar_one()

def cooldown(db):
    return db.execute(text("""SELECT max(available_at) FROM processing_tasks
        WHERE pool='text' AND last_error='Gemini quota reached' AND available_at>now()
          AND status IN ('retry','dead')""")).scalar_one()


def free_quota_ready(engine,settings):
    if getattr(settings,"ai_real_provider",None)!="gemini_free":return True
    with Session(engine) as db:
        if cooldown(db):
            return False
        return db.execute(text("""SELECT count(*)<:limit FROM ai_cost_reservations r JOIN ai_price_catalog p ON p.id=r.price_id
            JOIN model_registry m ON m.id=p.model_revision_id WHERE m.provider=\'gemini_free\' AND r.submitted_at >=
            date_trunc(\'day\',now() AT TIME ZONE \'America/Los_Angeles\') AT TIME ZONE \'America/Los_Angeles\'"""),
            {"limit":settings.gemini_free_max_requests_per_day}).scalar_one()

def cycle(engine,settings,cursors,*,page=run_page,worker=process_one,ready=provider_ready):
    counts={}
    offset=cursors.get("_stage_offset",0)
    allowed=enabled_stages(settings)
    stages=allowed[offset:]+allowed[:offset]
    pools=("history","text") if allowed==("text",) else ("history","fresh",*stages,"fusion")
    for pool in pools:
        if pool in STAGES and (not ready(engine,settings.gemini_paid_min_interval_seconds) or not free_quota_ready(engine,settings)):
            counts["provider_hold"]=counts.get("provider_hold",0)+1
            continue
        rows=page(engine,cursors.get(pool),limit=1)
        if not rows:
            cursors[pool]=None
            continue
        workspace,job=rows[0]
        cursors[pool]=job
        try:
            result=worker(engine,settings,workspace,job,pool)
        except Exception:
            logging.getLogger("safesphere.hackathon").error("Scoped sequential worker iteration failed")
            result="error"
        counts[result]=counts.get(result,0)+1
        if pool in STAGES and result not in ("idle","blocked","disabled"):
            cursors["_stage_offset"]=(allowed.index(pool)+1)%len(allowed)
    return counts

def _heartbeat_loop(engine,settings):
    from .ops import heartbeat
    while True:
        heartbeat(engine,settings,"hackathon_scheduler")
        time.sleep(20)


def main():
    from .config import get_settings
    from .db import get_engine
    settings=get_settings()
    if settings.safesphere_profile!="hackathon" or settings.ai_real_provider not in ("gemini_paid","gemini_free") or not settings.ai_real_scheduler_enabled or not configured(settings):
        raise SystemExit("Local sequential scheduler unavailable")
    # Local process-wide singleton; no DB transaction held during provider IO.
    # SQLite releases the lock automatically on process death.
    root=Path(__file__).resolve().parents[1]/"eval_runs"
    root.mkdir(parents=True,exist_ok=True)
    lock=sqlite3.connect(root/"hackathon_scheduler.lock.sqlite",timeout=0,isolation_level=None)
    try:
        try:lock.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError:raise SystemExit("Another local scheduler is running") from None
        engine=get_engine()
        threading.Thread(target=_heartbeat_loop,args=(engine,settings),daemon=True).start()
        cursors={}
        while True:
            counts=cycle(engine,settings,cursors)
            if not any(counts.get(k,0) for k in ("fetched","routed","hydrated","completed","reused")):
                time.sleep(2)
    finally:lock.close()

if __name__=="__main__":main()
