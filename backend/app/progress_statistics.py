"""Read bounded saved-comment and per-stage analysis progress counters."""
from sqlalchemy import text

TYPES=("text","image","gif","video","mixed","unknown")
OUTCOMES=("pending","analyzed","reused","partial","failed","unavailable","stale")
TERMINAL_STAGES=("succeeded","reused","partial","failed","unavailable")


def post_progress(db,workspace,connection,posts):
    ids=[p.id for p in posts]
    result={p.id:{"saved_unique":0,"versioned_unique":0,"available_unique":0,"by_type":dict.fromkeys(TYPES,0),
                  "provider_reported":p.comment_count,"statistics_updated_at":None,"analysis":None} for p in posts}
    params={"w":workspace,"c":connection,"ids":ids}
    for row in db.execute(text("""SELECT post_id,content_type,source_status,versioned,total,updated_at FROM post_statistics
        WHERE workspace_id=:w AND connection_id=:c AND post_id=ANY(:ids)"""),params).mappings():
        item=result[row["post_id"]]
        n=row["total"]
        item["saved_unique"]+=n
        item["versioned_unique"]+=n if row["versioned"] else 0
        item["available_unique"]+=n if row["source_status"]=="available" else 0
        item["by_type"][row["content_type"]]+=n
        stamp=row["updated_at"].isoformat()
        item["statistics_updated_at"]=max(stamp,item["statistics_updated_at"] or stamp)

    # One latest real run per selected post, prefer active/paused owner; never include synthetic receipts.
    runs=db.execute(text("""SELECT DISTINCT ON (r.post_id) r.job_id,r.post_id,r.status,r.monitor_enabled,r.budget_approved,
        r.history_closed,r.fresh_closed,r.fresh_partial,j.status AS history_status,j.coverage,j.pages_fetched
        FROM analysis_runs r JOIN comment_ingestion_jobs j ON j.id=r.job_id
        WHERE r.workspace_id=:w AND r.connection_id=:c AND r.post_id=ANY(:ids) AND r.profile='real'
        ORDER BY r.post_id,(r.status IN ('active','paused')) DESC,r.created_at DESC,r.job_id DESC"""),params).mappings().all()
    if not runs:
        return result
    by_job={}
    for row in runs:
        info={**dict(row),"job_id":str(row["job_id"]),"post_id":str(row["post_id"]),
              "outcomes":dict.fromkeys(OUTCOMES,0),"open_batches":[],"stages":[]}
        result[row["post_id"]]["analysis"]=info
        by_job[row["job_id"]]=info
    job_ids=list(by_job)
    for row in db.execute(text("SELECT job_id,outcome,total FROM analysis_run_statistics WHERE job_id=ANY(:ids)"),
                          {"ids":job_ids}).mappings():
        by_job[row["job_id"]]["outcomes"][row["outcome"]]=row["total"]
    for row in db.execute(text("""SELECT b.job_id,b.lane,b.page_number,b.member_count,
        count(m.comment_id) FILTER(WHERE m.outcome='pending') AS pending
        FROM analysis_batches b LEFT JOIN analysis_batch_members m ON m.batch_id=b.id
        WHERE b.job_id=ANY(:ids) AND b.status='open'
        GROUP BY b.id,b.job_id,b.lane,b.page_number,b.member_count"""),{"ids":job_ids}).mappings():
        by_job[row["job_id"]]["open_batches"].append({k:v for k,v in row.items() if k!="job_id"})

    # Stage-level counts come from durable stage rows and their actual worker
    # task envelopes. A claimed task is "running"; pending/retry are never
    # presented as completed. No comment text, API key or provider response is exposed.
    models={}
    for row in db.execute(text("""SELECT m.job_id,m.stage,g.provider,g.model_id,g.revision
        FROM analysis_run_models m JOIN model_registry g ON g.id=m.model_revision_id
        WHERE m.job_id=ANY(:ids)"""),{"ids":job_ids}).mappings():
        models.setdefault(row["job_id"],{})[row["stage"]]={"provider":row["provider"],"model":row["model_id"],
                                                            "revision":row["revision"]}
    stages=db.execute(text("""SELECT b.job_id,s.stage,count(*) AS total,
        count(*) FILTER(WHERE s.status IN ('succeeded','reused','partial','failed','unavailable')) AS processed,
        count(*) FILTER(WHERE s.status='succeeded') AS succeeded,
        count(*) FILTER(WHERE s.status='reused') AS reused,
        count(*) FILTER(WHERE s.status='partial') AS partial,
        count(*) FILTER(WHERE s.status='failed' OR t.status='dead') AS failed,
        count(*) FILTER(WHERE s.status='unavailable' OR t.status='cancelled') AS unavailable,
        count(*) FILTER(WHERE t.status='running' OR s.status='running') AS running,
        count(*) FILTER(WHERE s.status='pending' AND coalesce(t.status,'pending')='pending') AS queued,
        count(*) FILTER(WHERE s.status='retry' OR t.status='retry') AS retry
        FROM analysis_batches b
        JOIN analysis_batch_stages s ON s.batch_id=b.id
        LEFT JOIN processing_tasks t ON t.batch_id=s.batch_id AND t.comment_id=s.comment_id
          AND t.content_version=s.content_version AND t.pool=s.stage
        WHERE b.job_id=ANY(:ids) AND b.status='open'
        GROUP BY b.job_id,s.stage
        ORDER BY b.job_id,CASE s.stage WHEN 'text' THEN 1 WHEN 'image' THEN 2 WHEN 'gif' THEN 3
          WHEN 'video' THEN 4 WHEN 'fusion' THEN 5 ELSE 6 END"""),{"ids":job_ids}).mappings().all()
    for row in stages:
        meta=models.get(row["job_id"],{}).get(row["stage"],{})
        stage=row["stage"]
        if stage=="fusion":
            meta={"provider":"safesphere_internal","model":"Conservative fusion","revision":None}
        elif stage=="unknown_media":
            meta={"provider":None,"model":"Unsupported media","revision":None}
        by_job[row["job_id"]]["stages"].append({
            "stage":stage,"provider":meta.get("provider"),"model":meta.get("model"),
            "total":int(row["total"]),"processed":int(row["processed"]),
            "succeeded":int(row["succeeded"]),"reused":int(row["reused"]),
            "partial":int(row["partial"]),"failed":int(row["failed"]),
            "unavailable":int(row["unavailable"]),"running":int(row["running"]),
            "queued":int(row["queued"]),"retry":int(row["retry"]),
        })
    return result
