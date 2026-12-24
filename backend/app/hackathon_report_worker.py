"""Generate private, unapproved incident drafts for completed local runs.

Uses existing immutable case/report contracts. At most ten current retained
evidence snapshots per draft. A report is never an automatic legal conclusion
or approval to send. No external model calls from this worker.
"""
import logging,time
from uuid import uuid5,NAMESPACE_URL
from sqlalchemy import text
from sqlalchemy.orm import Session
from . import evidence,a4_reports,real_run
from .models import AuditLog

MARK="analysis.hackathon_drafts_"
STATES=("candidate","triage","under_review","confirmed","needs_context","reopened")

def enabled(s):
    return (s.safesphere_profile=="hackathon" and (s.ai_real_provider=="gemini_paid" and s.gemini_paid_project_confirmed or s.ai_real_provider=="gemini_free" and s.gemini_free_real_content_enabled) and s.ai_incidents_enabled and s.ai_evidence_enabled and s.ai_reports_enabled)

def event(db,row,kind,**meta):
    db.add(AuditLog(workspace_id=row["workspace_id"],actor_user_id=row["created_by"],event_type=MARK+kind,
                    object_type="social_post",object_id=row["post_id"],metadata_json={"job_id":str(row["job_id"]),**meta}))

def marker(db,w,job):
    return db.execute(text("""SELECT EXISTS(SELECT 1 FROM audit_logs WHERE workspace_id=:w
        AND event_type='analysis.run_created' AND metadata->>'job_id'=:j AND metadata->>'hackathon_auto_report'='true')"""),
        {"w":w,"j":str(job)}).scalar_one()

def status(db,w,job):
    if not marker(db,w,job):return None
    run=db.execute(text("SELECT status FROM analysis_runs WHERE workspace_id=:w AND job_id=:j"),{"w":w,"j":job}).scalar_one_or_none()
    if run=="stopped":return {"state":"stopped","queued":0,"ready":0,"failed":0,"skipped":0,"cases":[]}
    rows=db.execute(text("""SELECT a.event_type,a.metadata,j.status AS report_status
        FROM audit_logs a LEFT JOIN a4_report_jobs j ON j.workspace_id=a.workspace_id AND j.id::text=a.metadata->>'report_job_id'
        WHERE a.workspace_id=:w AND a.metadata->>'job_id'=:j AND a.event_type IN (:queued,:skipped,:done)
        ORDER BY a.created_at,a.id"""),{"w":w,"j":str(job),"queued":MARK+"queued","skipped":MARK+"skipped","done":MARK+"done"}).mappings().all()
    queued=[r for r in rows if r["event_type"]==MARK+"queued"]
    skipped=sum(len(r["metadata"].get("result_ids",[])) for r in rows if r["event_type"]==MARK+"skipped")
    ready=sum(r["report_status"]=="ready" for r in queued)
    failed=sum(r["report_status"] in ("failed","ambiguous",None) for r in queued)
    done=any(r["event_type"]==MARK+"done" for r in rows)
    state=("awaiting_analysis" if run!="completed" else "preparing") if not done else "rendering" if ready+failed<len(queued) else "review_ready" if ready and not failed and not skipped else "partial" if failed or skipped else "no_incident_drafts"
    return {"state":state,"queued":len(queued),"ready":ready,"failed":failed,"skipped":skipped,
            "cases":[{"case_id":r["metadata"]["case_id"],"status":r["report_status"]} for r in queued[:10]]}

def process_one(engine,s,*,workspace=None):
    if not enabled(s):return "disabled"
    with Session(engine) as db:
        # Only runs explicitly opted in at creation, not arbitrary historical data.
        hint=db.execute(text("""SELECT r.job_id,r.workspace_id,r.connection_id,r.post_id,j.created_by
            FROM analysis_runs r JOIN comment_ingestion_jobs j ON j.id=r.job_id
            JOIN workspaces w ON w.id=r.workspace_id AND w.status='active'
            JOIN social_connections c ON c.id=r.connection_id AND c.workspace_id=r.workspace_id AND c.status='connected' AND NOT c.is_demo
            JOIN workspace_memberships wm ON wm.workspace_id=r.workspace_id AND wm.user_id=j.created_by AND wm.role='owner' AND wm.status='active'
            JOIN users u ON u.id=j.created_by AND u.is_active
            WHERE r.profile='real' AND r.status='completed' AND NOT r.monitor_enabled
            AND j.status IN ('completed','failed') AND c.retention_days>0
            AND (CAST(:w AS uuid) IS NULL OR r.workspace_id=CAST(:w AS uuid))
            AND EXISTS(SELECT 1 FROM audit_logs a WHERE a.workspace_id=r.workspace_id AND a.event_type='analysis.run_created'
                AND a.metadata->>'job_id'=r.job_id::text AND a.metadata->>'hackathon_auto_report'='true')
            AND NOT EXISTS(SELECT 1 FROM audit_logs a WHERE a.workspace_id=r.workspace_id AND a.event_type=:done AND a.metadata->>'job_id'=r.job_id::text)
            AND NOT EXISTS(SELECT 1 FROM ai_incident_queue q WHERE q.workspace_id=r.workspace_id AND q.connection_id=r.connection_id AND q.post_id=r.post_id)
            ORDER BY r.created_at,r.job_id LIMIT 1"""),{"w":workspace,"done":MARK+"done"}).mappings().one_or_none()
        if not hint:return "idle"
        row=dict(hint);w,c,j,actor=row["workspace_id"],row["connection_id"],row["job_id"],row["created_by"]
        evidence.lock_scope(db,w,c)
        if not real_run._owner(db,w,actor) or not marker(db,w,j):return "blocked"
        params={"w":w,"c":c,"p":row["post_id"],"j":j,"job_text":str(j),"done":MARK+"done","queued":MARK+"queued","skipped":MARK+"skipped"}
        if db.execute(text("""SELECT EXISTS(SELECT 1 FROM audit_logs WHERE workspace_id=:w AND event_type=:done AND metadata->>'job_id'=:job_text)
            OR EXISTS(SELECT 1 FROM ai_incident_queue WHERE workspace_id=:w AND connection_id=:c AND post_id=:p)"""),params).scalar_one():
            return "idle"
        # Select a bounded page of not-yet-accounted-for current incident
        # candidates; choose one group at a time to preserve existing FK scope.
        rows=db.execute(text("""SELECT m.comment_id,m.content_version,m.result_id,m.group_id,m.observed_at,
                g.review_version,g.review_state,g.category
            FROM ai_incident_members m JOIN ai_incident_groups g ON g.id=m.group_id AND g.workspace_id=m.workspace_id AND g.connection_id=m.connection_id
            WHERE m.workspace_id=:w AND m.connection_id=:c AND m.post_id=:p AND m.job_id=:j
            AND NOT EXISTS(SELECT 1 FROM audit_logs a WHERE a.workspace_id=:w AND a.event_type IN (:queued,:skipped)
                AND a.metadata->>'job_id'=:job_text AND (a.metadata->'result_ids') ? m.result_id::text)
            ORDER BY m.group_id,m.comment_id LIMIT 10"""),params).mappings().all()
        if not rows:
            event(db,row,"done");db.commit();return "done"
        group=rows[0]["group_id"]
        choices=[r for r in rows if r["group_id"]==group]
        ids=[str(r["result_id"]) for r in choices]
        if choices[0]["review_state"] not in STATES:
            event(db,row,"skipped",result_ids=ids,reason="incident_review_state")
            db.commit();return "skipped"
        # Explicitly describe run coverage and never treat partial as safe.
        outcomes=dict(db.execute(text("SELECT outcome,total FROM analysis_run_statistics WHERE job_id=:j"),params).all())
        coverage=db.execute(text("SELECT coverage FROM comment_ingestion_jobs WHERE id=:j"),params).scalar_one()
        note=("Automatically prepared from the completed local analysis run; no human review yet. "
              +("Scope: previously saved, owner-reviewed versions only; not a fresh Facebook-wide retrieval. " if s.ai_real_provider=="gemini_free" else "")
              +"Run coverage: "+str(coverage or "unknown")+". Outcomes: "
              +", ".join(f"{k}={v}" for k,v in sorted(outcomes.items()))
              +". This draft covers only the listed current incident evidence, not every comment on the post.")
        key=str(uuid5(NAMESPACE_URL,"safesphere-hackathon-case:"+str(j)+":"+":".join(ids)))
        req={"request_id":key,"group_id":str(group),"expected_version":choices[0]["review_version"],
             "title":"Hackathon draft — "+choices[0]["category"].replace("_"," "),
             "items":[{"comment_id":str(r["comment_id"]),"content_version":r["content_version"],"result_id":str(r["result_id"])} for r in choices]}
        try:
            # Both immutable case and report job are committed together. If an
            # exact input is stale/expired, record that skip instead of looping.
            with db.begin_nested():
                case=evidence.create_case(db,w,c,actor,req,unreviewed_draft=True,commit=False)
                items,_=evidence.evidence_rows(db,w,c,case)
                report=a4_reports.enqueue(db,w,c,actor,case,{"request_id":str(uuid5(NAMESPACE_URL,key+":report")),
                    "expected_revision":1,"evidence_ids":[str(i["id"]) for i in items],
                    "as_of":min(max(r["observed_at"].date() for r in choices),a4_reports.date.today()).isoformat(),
                    "language":"en","query":"","review_note":note,"requested_action":"Human review only",
                    "mode":"local","max_charge_usd":"0"},s,commit=False)
            event(db,row,"queued",result_ids=ids,case_id=str(case),report_job_id=str(report))
            db.commit();return "queued"
        except ValueError:
            # Group-level validation may fail on one stale item; record exact
            # coverage gap rather than silently inventing a finding.
            event(db,row,"skipped",result_ids=ids,reason="snapshot_or_report_unavailable")
            db.commit();return "skipped"

def main():
    from .config import get_settings
    from .db import get_engine
    s=get_settings()
    if not enabled(s):raise SystemExit("Local report draft worker unavailable")
    while True:
        try:result=process_one(get_engine(),s)
        except Exception:
            logging.getLogger("safesphere.hackathon").error("Automatic report draft iteration failed")
            result="error"
        if result not in ("queued","skipped","done"):time.sleep(2)

if __name__=="__main__":main()
