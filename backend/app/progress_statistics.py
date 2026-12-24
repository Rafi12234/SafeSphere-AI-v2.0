"""Read bounded counters, never count full comment or run history on a poll."""
from sqlalchemy import text

TYPES=("text","image","gif","video","mixed","unknown")
OUTCOMES=("pending","analyzed","reused","partial","failed","unavailable","stale")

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
        info={**dict(row),"job_id":str(row["job_id"]),"post_id":str(row["post_id"]),"outcomes":dict.fromkeys(OUTCOMES,0),"open_batches":[]}
        result[row["post_id"]]["analysis"]=info
        by_job[row["job_id"]]=info
    for row in db.execute(text("SELECT job_id,outcome,total FROM analysis_run_statistics WHERE job_id=ANY(:ids)"),{"ids":list(by_job)}).mappings():
        by_job[row["job_id"]]["outcomes"][row["outcome"]]=row["total"]
    for row in db.execute(text("""SELECT b.job_id,b.lane,b.page_number,b.member_count,
        count(m.comment_id) FILTER(WHERE m.outcome='pending') AS pending
        FROM analysis_batches b LEFT JOIN analysis_batch_members m ON m.batch_id=b.id
        WHERE b.job_id=ANY(:ids) AND b.status='open' GROUP BY b.id,b.job_id,b.lane,b.page_number,b.member_count"""),{"ids":list(by_job)}).mappings():
        by_job[row["job_id"]]["open_batches"].append({k:v for k,v in row.items() if k!="job_id"})
    return result
