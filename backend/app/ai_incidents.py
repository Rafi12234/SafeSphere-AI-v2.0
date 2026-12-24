"""SS-020 incremental, scoped A3 candidate grouping; not a legal verdict.

Only current terminal real modality/fusion receipts. Stable provider author
IDs are used only inside one authorized Page; unknown stays per-comment.
No model calls, name matching, profile inference or coordinated-attack claim.
"""
from datetime import timezone,timedelta
from sqlalchemy import select,text
from sqlalchemy.orm import Session
from .models import Workspace,SocialConnection
from .processing_queue import _authorized
from .ai_results import current_results,digest

RANK={"none":0,"low":1,"medium":2,"high":3,"critical":4}

def group_identity(workspace,connection,comment,author,category,stamp):
    day=stamp.astimezone(timezone.utc).date()
    start=day-timedelta(days=day.weekday())
    # Uncertain candidates are individual review items, never pattern claims.
    known=author is not None and category!="uncertain"
    key=digest([str(workspace),str(connection),"author" if known else "comment",
        str(author if known else comment),category,start.isoformat()])
    return key,"scoped_provider_author" if known else "single_comment",start

def latest_candidate(db,scope):
    source=db.execute(text("""SELECT c.current_version,c.source_status,
        coalesce(c.published_at,c.first_seen_at,c.created_at) AS observed_at,
        a.id AS verified_author
        FROM social_comments c LEFT JOIN social_authors a ON a.id=c.author_id
          AND a.workspace_id=c.workspace_id AND a.connection_id=c.connection_id
          AND a.identity_quality='provider_id' AND a.provider_author_id IS NOT NULL AND NOT a.is_demo
        WHERE c.id=:comment_id AND c.workspace_id=:workspace_id AND c.connection_id=:connection_id
          AND c.post_id=:post_id AND NOT c.is_demo"""),scope).mappings().one_or_none()
    if not source or source["source_status"]!="available":
        return None
    run=db.execute(text("""SELECT r.job_id FROM analysis_runs r
        WHERE r.workspace_id=:workspace_id AND r.connection_id=:connection_id AND r.post_id=:post_id
          AND r.profile='real'
          -- Selective trials must not retire a different comment's incident.
          AND (NOT EXISTS(SELECT 1 FROM gemini_free_run_consents f WHERE f.job_id=r.job_id)
               OR EXISTS(SELECT 1 FROM gemini_free_run_inputs i WHERE i.job_id=r.job_id AND i.comment_id=:comment_id))
        ORDER BY (r.status IN ('active','paused')) DESC,r.created_at DESC,r.job_id DESC LIMIT 1"""),scope).scalar_one_or_none()
    if run is None:
        return None
    params={**scope,"job":run,"version":source["current_version"]}
    owned=db.execute(text("""SELECT owner_batch_id,outcome FROM analysis_run_current
        WHERE job_id=:job AND comment_id=:comment_id AND content_version=:version AND is_current
          AND outcome IN ('analyzed','reused','partial')"""),params).mappings().one_or_none()
    if owned is None:
        return None
    stages=db.execute(text("""SELECT stage FROM analysis_batch_stages WHERE batch_id=:b
        AND comment_id=:comment_id AND content_version=:version ORDER BY stage"""),
        {**params,"b":owned["owner_batch_id"]}).scalars().all()
    if not stages:
        return None
    final="fusion" if "fusion" in stages else stages[0] if len(stages)==1 else None
    results=current_results(db,scope["workspace_id"],scope["connection_id"],scope["post_id"],run,scope["comment_id"])
    result=next((r for r in results if r["stage"]==final),None)
    if not result:
        return None
    payload=result["payload"];category=payload["primary_label"]
    if category=="safe" or (category=="uncertain" and not payload["requires_review"]):
        return None
    key,kind,window=group_identity(scope["workspace_id"],scope["connection_id"],scope["comment_id"],
        source["verified_author"],category,source["observed_at"])
    return {**params,"group_key":key,"kind":kind,"window":window,"category":category,
        "result_id":result["result_id"],"stage":final,"severity":RANK[payload["severity"]],
        "partial":payload["coverage"]!="complete","observed":source["observed_at"],"payload":payload}

def _project(db,scope):
    candidate=latest_candidate(db,scope)
    if candidate is None:
        db.execute(text("DELETE FROM ai_incident_members WHERE comment_id=:comment_id AND workspace_id=:workspace_id AND connection_id=:connection_id"),scope)
        return
    db.execute(text("""INSERT INTO ai_incident_groups(workspace_id,connection_id,group_key,category,identity_kind,window_start)
        VALUES(:workspace_id,:connection_id,:group_key,:category,:kind,:window)
        ON CONFLICT(workspace_id,connection_id,group_key) DO NOTHING"""),candidate)
    group=db.execute(text("""SELECT id FROM ai_incident_groups WHERE workspace_id=:workspace_id
        AND connection_id=:connection_id AND group_key=:group_key"""),candidate).scalar_one()
    db.execute(text("""INSERT INTO ai_incident_members(comment_id,group_id,workspace_id,connection_id,post_id,job_id,
        content_version,result_id,stage,severity_rank,partial,observed_at,recheck_due_at)
        VALUES(:comment_id,:group,:workspace_id,:connection_id,:post_id,:job,:version,:result_id,:stage,:severity,:partial,:observed,now()+interval '5 minutes')
        ON CONFLICT(comment_id) DO UPDATE SET group_id=excluded.group_id,job_id=excluded.job_id,
        content_version=excluded.content_version,result_id=excluded.result_id,stage=excluded.stage,severity_rank=excluded.severity_rank,
        partial=excluded.partial,observed_at=excluded.observed_at,recheck_due_at=excluded.recheck_due_at"""),{**candidate,"group":group})

def process_one(engine,*,workspace_id=None):
    # Select a hint without locking, then follow the workspace/connection
    # ordering shared with ingestion and result settlement.
    with Session(engine) as db:
        params={"w":workspace_id}
        scope=db.execute(text("""SELECT comment_id,workspace_id,connection_id,post_id FROM ai_incident_queue
            WHERE available_at<=now() AND (CAST(:w AS uuid) IS NULL OR workspace_id=CAST(:w AS uuid))
            ORDER BY available_at,comment_id LIMIT 1"""),params).mappings().one_or_none()
        if scope is None:
            scope=db.execute(text("""SELECT comment_id,workspace_id,connection_id,post_id FROM ai_incident_members
                WHERE recheck_due_at<=now() AND (CAST(:w AS uuid) IS NULL OR workspace_id=CAST(:w AS uuid))
                ORDER BY recheck_due_at,comment_id LIMIT 1"""),params).mappings().one_or_none()
        if scope is None:
            return False
        scope=dict(scope)
        w=db.scalar(select(Workspace).where(Workspace.id==scope["workspace_id"]).with_for_update())
        conn=db.scalar(select(SocialConnection).where(SocialConnection.id==scope["connection_id"]).with_for_update())
        if w is None or w.status!="active" or not _authorized(conn,scope["workspace_id"]):
            # No result exposure or work while authorization is absent.
            db.execute(text("UPDATE ai_incident_queue SET available_at=now()+interval '5 minutes' WHERE comment_id=:comment_id"),scope)
            db.execute(text("UPDATE ai_incident_members SET recheck_due_at=now()+interval '5 minutes' WHERE comment_id=:comment_id"),scope)
        else:
            _project(db,scope)
            db.execute(text("DELETE FROM ai_incident_queue WHERE comment_id=:comment_id"),scope)
        db.commit()
        return True

def page_groups(db,w,c,after=None,limit=25):
    rows=db.execute(text("""SELECT g.id,g.category,g.identity_kind,g.window_start,g.current_count,
        g.review_state,g.review_version,g.updated_at,
        (SELECT m.severity_rank FROM ai_incident_members m WHERE m.group_id=g.id ORDER BY m.severity_rank DESC LIMIT 1) AS severity_rank
        FROM ai_incident_groups g WHERE g.workspace_id=:w AND g.connection_id=:c AND g.current_count>0
          AND (CAST(:after AS uuid) IS NULL OR g.id>CAST(:after AS uuid))
        ORDER BY g.id LIMIT :limit"""),{"w":w,"c":c,"after":after,"limit":limit+1}).mappings().all()
    return rows[:limit],len(rows)>limit

def evidence_page(db,w,c,group,after=None,limit=25):
    rows=db.execute(text("""SELECT comment_id,workspace_id,connection_id,post_id,result_id,content_version,job_id,stage,observed_at
        FROM ai_incident_members WHERE group_id=:g AND workspace_id=:w AND connection_id=:c
          AND (CAST(:after AS uuid) IS NULL OR comment_id>CAST(:after AS uuid))
        ORDER BY comment_id LIMIT :limit"""),{"g":group,"w":w,"c":c,"after":after,"limit":limit+1}).mappings().all()
    items=[]
    for row in rows[:limit]:
        candidate=latest_candidate(db,dict(row))
        if candidate is None or candidate["result_id"]!=row["result_id"] or candidate["job"]!=row["job_id"]:
            items.append({"comment_id":row["comment_id"],"status":"stale"})
        else:
            items.append({"comment_id":row["comment_id"],"post_id":row["post_id"],"job_id":row["job_id"],
                "content_version":row["content_version"],"result_id":row["result_id"],"observed_at":row["observed_at"],
                "status":"current","assessment":candidate["payload"]})
    return items,rows[limit-1]["comment_id"] if len(rows)>limit else None

TRANSITIONS={
    "candidate":{"triage","under_review","needs_context","dismissed"},
    "triage":{"under_review","needs_context","dismissed"},
    "under_review":{"confirmed","dismissed","needs_context"},
    "needs_context":{"under_review","dismissed"},
    "confirmed":{"resolved","reopened"},
    "dismissed":{"reopened"},
    "resolved":{"reopened"},
    "reopened":{"under_review","needs_context","dismissed"},
}

def review(db,w,c,group,actor,expected,state,reason):
    # Actor permissions are checked by HTTP boundary; exact version prevents
    # a reviewer approving an incident changed by concurrent projection.
    row=db.execute(text("""SELECT review_state,review_version FROM ai_incident_groups
        WHERE id=:g AND workspace_id=:w AND connection_id=:c FOR UPDATE"""),{"g":group,"w":w,"c":c}).mappings().one_or_none()
    if row is None or row["review_version"]!=expected:
        raise ValueError("Incident changed; reload before review")
    if state not in TRANSITIONS[row["review_state"]] or not 1<=len(reason.strip())<=1000:
        raise ValueError("Invalid review transition or reason")
    p={"g":group,"w":w,"c":c,"u":actor,"v":expected,"old":row["review_state"],"new":state,"reason":reason.strip()}
    db.execute(text("""INSERT INTO ai_incident_reviews(group_id,workspace_id,connection_id,actor_user_id,expected_version,
        previous_state,new_state,reason) VALUES(:g,:w,:c,:u,:v,:old,:new,:reason)"""),p)
    db.execute(text("UPDATE ai_incident_groups SET review_state=:new,review_version=review_version+1,updated_at=now() WHERE id=:g"),p)
    db.commit()
    return expected+1

def main():
    import argparse,time
    from .config import get_settings
    from .db import get_engine
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once",action="store_true")
    args=parser.parse_args()
    if not get_settings().ai_incidents_enabled:
        raise SystemExit("A3 incident worker disabled")
    from .ops import heartbeat
    while True:
        worked=process_one(get_engine())
        heartbeat(get_engine(),get_settings(),'a3')
        if args.once:
            return
        if not worked:
            time.sleep(2)

if __name__=="__main__":
    main()
