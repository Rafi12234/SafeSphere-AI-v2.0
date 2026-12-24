"""Bounded round-robin real-run worker. One independent process per pool.

No network access without explicit real-run and scheduler flags and per-run
checks. Scope leases remain authoritative across multiple worker processes.
"""
import argparse,time,logging
from sqlalchemy import text
from sqlalchemy.orm import Session
from .real_run import POOLS,configured,process_one

def run_page(engine,after=None,limit=25):
    if not 1<=limit<=25:
        raise ValueError("Invalid run page bound")
    with Session(engine) as db:
        rows=db.execute(text("""SELECT workspace_id,job_id FROM analysis_runs
            WHERE profile='real' AND status='active' AND budget_approved
              AND (CAST(:after AS uuid) IS NULL OR job_id>CAST(:after AS uuid))
            ORDER BY job_id LIMIT :limit"""),{"after":after,"limit":limit}).all()
    return [(w,j) for w,j in rows]

def process_round(engine,settings,pool,after=None,*,client_factory=None):
    if pool not in POOLS:
        raise ValueError("Invalid pool")
    if not settings.ai_real_scheduler_enabled or not configured(settings):
        return None,{"disabled":1}
    counts={}
    if pool=="text" and settings.ai_a1_async_batch_transfer_approved:
        from .a1_async_batch import poll_one
        result=poll_one(engine,settings,client_factory=client_factory)
        if result not in ("idle","disabled"):
            counts["async_"+result]=1
    rows=run_page(engine,after)
    if not rows:
        return None,counts
    for workspace,job in rows:
        try:
            result=process_one(engine,settings,workspace,job,pool,client_factory=client_factory)
        except Exception:
            logging.getLogger("safesphere.scheduler").error("Scoped run iteration failed")
            result="error"
        counts[result]=counts.get(result,0)+1
    return rows[-1][1] if len(rows)==25 else None,counts

def main():
    from .config import get_settings
    from .db import get_engine
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pool",choices=POOLS,required=True)
    parser.add_argument("--once",action="store_true")
    args=parser.parse_args()
    settings=get_settings()
    if not settings.ai_real_scheduler_enabled or not configured(settings):
        raise SystemExit("Real scheduler disabled; review activation guide")
    from .ops import heartbeat
    engine=get_engine();after=None
    while True:
        after,counts=process_round(engine,settings,args.pool,after)
        heartbeat(engine,settings,'scheduler_'+args.pool,error=bool(counts.get('error')))
        if args.once:
            print(counts)
            return
        if not any(counts.get(k,0) for k in ("fetched","routed","hydrated","completed","reused")):
            time.sleep(2)

if __name__=="__main__":
    main()
