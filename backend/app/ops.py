"""SS-037: redacted process metrics, bounded queue probes and opt-in operator sampler.

No automatic remediation, provider calls or production backup from this module.
"""
import json,time,logging,threading
from collections import deque
from uuid import uuid4
from sqlalchemy import text
from sqlalchemy.orm import Session

LOG=logging.getLogger("safesphere.ops")
INSTANCE=uuid4()
LAST={}
LOCK=threading.Lock()
SAMPLES=deque(maxlen=4096)
WORKERS={"ingestion","media","a3","a4","a5","telegram","hackathon_scheduler",*("scheduler_"+s for s in ("history","fresh","text","image","gif","video","fusion"))}
BUCKETS=(10,25,50,100,250,500,1000,2500,5000,10000,30000)
def api_record(elapsed,status):
    with LOCK:SAMPLES.append((time.monotonic(),max(0,elapsed),int(status)))
def api_snapshot():
    with LOCK:rows=[(ms,status) for ts,ms,status in SAMPLES if time.monotonic()-ts<=300]
    values=sorted(ms for ms,_ in rows)
    def p(n):
        return round(values[min(len(values)-1,max(0,(len(values)*n+99)//100-1))],3) if values else None
    return {"scope":"current_api_process_recent_5m_up_to_4096","count":len(values),"p50_ms":p(50),"p95_ms":p(95),"p99_ms":p(99),"server_errors":sum(s>=500 for _,s in rows)}

def heartbeat(engine,settings,worker,*,error=False):
    if not settings.ops_enabled or worker not in WORKERS:return
    current=time.monotonic()
    # No database round trip per processing task.
    if current-LAST.get(worker,-1e9)<30:return
    LAST[worker]=current
    try:
        with Session(engine) as db:
            db.execute(text("""INSERT INTO ops_worker_heartbeats(instance_id,worker,state) VALUES(:id,:w,:s)
              ON CONFLICT(instance_id) DO UPDATE SET state=excluded.state,updated_at=now()"""),
              {"id":INSTANCE,"w":worker,"s":"error" if error else "healthy"})
            db.commit()
    except Exception:LOG.warning("Worker heartbeat unavailable")
QUEUES={
 "ingestion":("comment_ingestion_jobs","status IN ('pending','retry')","available_at"),
 "processing":("processing_tasks","status IN ('pending','retry')","available_at"),
 "media":("comment_media","capture_status IN ('pending','retry')","capture_due_at"),
 "outbox":("outbox_events","dispatched_at IS NULL","available_at"),
 "report":("a4_report_jobs","status='pending'","created_at"),
 "copilot":("a5_turns","status='pending'","created_at"),
 "telegram":("telegram_outbox","status='pending'","available_at"),
}
def expected_workers(s):
    # Hackathon mode is hosted by one API-owned scheduler thread. The queue
    # names remain internal implementation details, not separate processes.
    if getattr(s, "safesphere_profile", None) == "hackathon":
        return {"hackathon_scheduler"}
    result=set()
    for flag,worker in ((s.comment_ingestion_enabled,"ingestion"),(s.media_storage_enabled,"media"),(s.ai_incidents_enabled,"a3"),
        (s.ai_reports_enabled,"a4"),(s.ai_copilot_enabled,"a5"),(s.telegram_enabled,"telegram")):
        if flag:result.add(worker)
    if s.ai_real_scheduler_enabled:
        result.update(x for x in WORKERS if x.startswith("scheduler_"))
    return result
def sample(db,settings):
    # Each probe capped and statement timeout; no tenant identifiers or content.
    db.execute(text("SET LOCAL statement_timeout = '5000ms'"))
    queues={};alerts=[]
    for name,(table,where,due) in QUEUES.items():
        q=db.execute(text(f"""SELECT count(*) AS sampled,coalesce(max(extract(epoch from now()-due_at)),0) AS oldest
          FROM (SELECT {due} AS due_at FROM {table} WHERE {where} AND {due}<=now() ORDER BY {due} LIMIT 1001) q""")).mappings().one()
        queues[name]={"due_at_least":min(q["sampled"],1000),"capped":q["sampled"]>1000,"oldest_due_seconds":max(0,int(q["oldest"]))}
        if q["sampled"] and q["oldest"]>settings.ops_queue_alert_seconds:alerts.append("queue_lag:"+name)
    active=db.execute(text("""SELECT worker,count(*) FILTER(WHERE state='healthy') AS healthy,count(*) FILTER(WHERE state='error') AS errors
        FROM ops_worker_heartbeats WHERE updated_at>now()-make_interval(secs=>:seconds) GROUP BY worker"""),{"seconds":settings.ops_heartbeat_stale_seconds}).mappings().all()
    by={r["worker"]:{"healthy":r["healthy"],"errors":r["errors"]} for r in active}
    for worker in sorted(expected_workers(settings)):
        if not by.get(worker,{}).get("healthy"):alerts.append("worker_missing_or_error:"+worker)
    budget=db.execute(text("""SELECT count(*) FROM (SELECT 1 FROM ai_workspace_budgets WHERE spent_usd+reserved_usd>cap_usd LIMIT 1001) q""")).scalar_one()
    if budget:alerts.append("workspace_cap_exceeded")
    ambiguous=db.execute(text("""SELECT EXISTS(SELECT 1 FROM ai_cost_reservations WHERE status='ambiguous'
       UNION ALL SELECT 1 FROM a4_report_jobs WHERE status='ambiguous'
       UNION ALL SELECT 1 FROM a5_turns WHERE status='ambiguous'
       UNION ALL SELECT 1 FROM telegram_outbox WHERE status='ambiguous')""")).scalar_one()
    if ambiguous:alerts.append("ambiguous_external_receipt")
    return {"queues":queues,"workers":by,"over_cap_at_least":min(budget,1000),"ambiguous_receipt":ambiguous,
        "alerts":alerts,"thresholds":{"queue_lag_seconds":settings.ops_queue_alert_seconds,"heartbeat_stale_seconds":settings.ops_heartbeat_stale_seconds},
        "scope":"global_redacted_operator_only"}
def collect(engine,settings):
    with Session(engine) as db:
        data=sample(db,settings)
        db.execute(text("INSERT INTO ops_health_samples(payload) VALUES(CAST(:p AS jsonb))"),{"p":json.dumps(data)})
        db.execute(text("DELETE FROM ops_health_samples WHERE sampled_at<now()-interval '7 days'"))
        db.execute(text("DELETE FROM ops_worker_heartbeats WHERE updated_at<now()-interval '7 days'"))
        db.execute(text("DELETE FROM auth_attempt_buckets WHERE bucket_start<now()-interval '1 day'"))
        db.commit()
    return data
def main():
    import argparse
    from .config import get_settings
    from .db import get_engine
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("--once",action="store_true");args=p.parse_args()
    s=get_settings()
    if not s.ops_enabled:raise SystemExit("OPS_ENABLED is false")
    while True:
        try:
            data=collect(get_engine(),s)
            print(json.dumps(data),flush=True)
        except Exception:
            LOG.error("Operational sample unavailable")
            if args.once:raise SystemExit(1) from None
        if args.once:return
        time.sleep(60)
if __name__=="__main__":main()
