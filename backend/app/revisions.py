"""Scoped multi-turn review; no model-supplied facts or automatic approval."""
from datetime import datetime,timezone
import json
from sqlalchemy import text
from fastapi import HTTPException
from . import evidence,reports_api,a4_reports,a5_provider,a5_copilot,mcp_tools
from .ai_results import digest
from fastapi.encoders import jsonable_encoder

def now():return datetime.now(timezone.utc)
def p(w,c,a,case,report,**kw):return {"w":w,"c":c,"a":a,"case":case,"report":report,**kw}
def base(db,w,c,case,report,*,latest):
    row=reports_api.report_record(db,w,c,case,report)
    record=evidence.case_row(db,w,c,case)
    if latest:
        ident=db.execute(text("""SELECT id FROM report_versions WHERE workspace_id=:w AND connection_id=:c AND case_id=:case
            ORDER BY version_number DESC LIMIT 1"""),{"w":w,"c":c,"case":case}).scalar_one_or_none()
        if ident!=report or record["status"]=="closed":raise ValueError("Select the latest open report version")
    return row,record
def lock(db,w,c):
    evidence.lock_scope(db,w,c)
def create(db,w,c,a,case,report,request):
    lock(db,w,c)
    row,record=base(db,w,c,case,report,latest=True)
    if row["manifest_hash"]!=request["expected_manifest_hash"] or record["revision"]!=request["expected_case_revision"]:
        raise ValueError("Report or case changed")
    old=db.execute(text("""SELECT id,base_report_id,base_manifest_hash,case_revision FROM report_revision_threads
        WHERE workspace_id=:w AND connection_id=:c AND actor_user_id=:a AND request_id=:rid"""),
        p(w,c,a,case,report,rid=request["request_id"])).mappings().one_or_none()
    if old:
        if old["base_report_id"]!=report or old["base_manifest_hash"]!=row["manifest_hash"] or old["case_revision"]!=record["revision"]:
            raise ValueError("Request ID reused")
        return old["id"]
    ident=db.execute(text("""INSERT INTO report_revision_threads(workspace_id,connection_id,case_id,base_report_id,
        base_manifest_hash,actor_user_id,request_id,case_revision,retention_until)
        VALUES(:w,:c,:case,:report,:hash,:a,:rid,:rev,least(:retention,now()+interval '24 hours')) RETURNING id"""),
        p(w,c,a,case,report,hash=row["manifest_hash"],rid=request["request_id"],rev=record["revision"],retention=row["retention_until"])).scalar_one()
    evidence.audit(db,w,a,"revision_opened",case,thread_id=str(ident),base_report_id=str(report));db.commit();return ident
def thread(db,w,c,a,case,report,ident,*,write=False):
    row=db.execute(text("""SELECT * FROM report_revision_threads WHERE id=:id AND workspace_id=:w AND connection_id=:c
        AND actor_user_id=:a AND case_id=:case AND base_report_id=:report"""+(" FOR UPDATE" if write else "")),
        p(w,c,a,case,report,id=ident)).mappings().one_or_none()
    if not row:raise HTTPException(404,"Revision unavailable")
    if row["retention_until"]<=now() or row["state"]=="expired":raise HTTPException(410,"Revision expired")
    original,record=base(db,w,c,case,report,latest=write and row["state"]!="queued")
    if original["manifest_hash"]!=row["base_manifest_hash"] or (write and row["case_revision"]!=record["revision"]):
        raise ValueError("Revision base changed")
    return dict(row),original
def messages(db,ident):
    return [dict(x) for x in db.execute(text("""SELECT id,position,source,source_ref,body,created_at FROM report_revision_messages
        WHERE thread_id=:id ORDER BY position LIMIT 10"""),{"id":ident}).mappings().all()]
def check_edit(row,rev):
    if row["state"] not in ("open","proposed") or row["revision"]!=rev:raise ValueError("Revision changed; reload")
def append(db,w,c,a,case,report,ident,request):
    lock(db,w,c);row,_=thread(db,w,c,a,case,report,ident,write=True)
    rh=digest(request)
    old=db.execute(text("SELECT request_hash FROM report_revision_messages WHERE thread_id=:id AND request_id=:rid"),
        {"id":ident,"rid":request["request_id"]}).scalar_one_or_none()
    if old:
        if old!=rh:raise ValueError("Request ID reused")
        return row["revision"]
    check_edit(row,request["expected_revision"])
    source=request["source"];ref=request.get("source_ref");body=request.get("body")
    expiry=row["retention_until"]
    if source=="web":
        if ref or not isinstance(body,str) or not body.strip():raise ValueError("Reviewer note required")
        body=body.strip()
    elif source=="telegram":
        if not ref or body is not None:raise ValueError("Select exact Telegram feedback")
        feedback=db.execute(text("""SELECT f.body,f.retention_until FROM telegram_feedback f JOIN telegram_links l ON l.id=f.link_id
            WHERE f.id=:ref AND f.workspace_id=:w AND f.connection_id=:c AND f.actor_user_id=:a AND f.retention_until>now()
            AND l.revoked_at IS NULL"""),p(w,c,a,case,report,ref=ref)).mappings().one_or_none()
        if not feedback:raise HTTPException(404,"Feedback unavailable")
        body=feedback["body"];expiry=min(expiry,feedback["retention_until"])
    elif source=="a5":
        if not ref or body is not None:raise ValueError("Select exact A5 turn")
        turn=db.execute(text("""SELECT * FROM a5_turns WHERE id=:ref AND workspace_id=:w AND connection_id=:c
            AND actor_user_id=:a AND status='ready' AND retention_until>now() AND server='safety' AND tool='get_report_version'"""),
            p(w,c,a,case,report,ref=ref)).mappings().one_or_none()
        if not turn or turn["arguments"]!={"case_id":str(case),"report_id":str(report)}:raise HTTPException(404,"A5 turn unavailable")
        data=a5_copilot.stable(jsonable_encoder(mcp_tools.report(db,mcp_tools.Context(a,w,c,ident),mcp_tools.Report(case_id=case,report_id=report))))
        if digest(data)!=turn["context_hash"]:raise ValueError("A5 context changed")
        focus=a5_provider.validate(turn["selection"],len(a5_copilot.cards(data)))["focus"]
        body="A5 review focus (not factual findings): "+", ".join(x.replace("_"," ") for x in focus)
        expiry=min(expiry,turn["retention_until"])
    else:raise ValueError("Unknown source")
    existing=messages(db,ident)
    if len(existing)>=10 or (ref and any(str(x["source_ref"])==str(ref) and x["source"]==source for x in existing)):
        raise ValueError("Revision message limit or duplicate reference")
    db.execute(text("""INSERT INTO report_revision_messages(thread_id,request_id,request_hash,position,source,source_ref,body)
        VALUES(:id,:rid,:rh,:position,:source,:ref,:body)"""),{"id":ident,"rid":request["request_id"],"rh":rh,
        "position":len(existing)+1,"source":source,"ref":ref,"body":body})
    rev=db.execute(text("""UPDATE report_revision_threads SET revision=revision+1,state='open',proposal=NULL,proposal_hash=NULL,
        retention_until=:expiry,updated_at=now() WHERE id=:id RETURNING revision"""),{"id":ident,"expiry":expiry}).scalar_one()
    evidence.audit(db,w,a,"revision_feedback",case,thread_id=str(ident),source=source);db.commit();return rev
def suggested(row,original,notes):
    m=original["report_manifest"]
    additions="\n".join(f"{x['source']} reviewer feedback (unverified): {x['body']}" for x in notes)
    note=m["review_note"]+("\n"+additions if additions else "")
    return {"review_note":note if len(note)<=2000 else m["review_note"],"needs_manual_condense":len(note)>2000,
        "requested_action":m["requested_action"],"language":m["language"],"query":m["query"],"evidence_ids":[x["id"] for x in m["evidence"]],
        "as_of":m["as_of"],"mode":"local","max_charge_usd":"0"}
def propose(db,w,c,a,case,report,ident,request):
    lock(db,w,c);row,original=thread(db,w,c,a,case,report,ident,write=True)
    check_edit(row,request["expected_revision"])
    if not messages(db,ident):raise ValueError("Add reviewer feedback before proposing")
    payload=reports_api.ReportInput.model_validate({**request["draft"],"request_id":str(ident),"expected_revision":row["case_revision"]}).model_dump(mode="json")
    items,_=evidence.evidence_rows(db,w,c,case,limit=25)
    available={str(i["id"]) for i in items if i["status"]=="available"}
    if len(set(payload["evidence_ids"]))!=len(payload["evidence_ids"]) or not set(payload["evidence_ids"])<=available:
        raise ValueError("Select exact retained evidence")
    if not payload["review_note"].strip() or not payload["requested_action"].strip():raise ValueError("Reviewer note and action required")
    h=digest([row["base_manifest_hash"],payload])
    db.execute(text("""UPDATE report_revision_threads SET revision=revision+1,state='proposed',proposal=CAST(:p AS jsonb),proposal_hash=:h,
        updated_at=now() WHERE id=:id"""),{"p":json.dumps(payload,ensure_ascii=False),"h":h,"id":ident})
    evidence.audit(db,w,a,"revision_proposed",case,thread_id=str(ident),proposal_hash=h);db.commit();return h
def submit(db,w,c,a,case,report,ident,request,settings):
    lock(db,w,c);row,_=thread(db,w,c,a,case,report,ident,write=True)
    if row["state"]=="queued":
        if request["expected_proposal_hash"]!=row["proposal_hash"]:raise ValueError("Proposal changed")
        return row["job_id"]
    check_edit(row,request["expected_revision"])
    if row["state"]!="proposed" or row["proposal_hash"]!=request["expected_proposal_hash"] or digest([row["base_manifest_hash"],row["proposal"]])!=row["proposal_hash"]:
        raise ValueError("Exact proposal review required")
    job=a4_reports.enqueue(db,w,c,a,case,row["proposal"],settings,commit=False)
    db.execute(text("""UPDATE report_revision_threads SET revision=revision+1,state='queued',job_id=:job,updated_at=now() WHERE id=:id"""),
        {"id":ident,"job":job})
    evidence.audit(db,w,a,"revision_queued",case,thread_id=str(ident),job_id=str(job));db.commit();return job
def read(db,w,c,a,case,report,ident):
    row,original=thread(db,w,c,a,case,report,ident)
    notes=messages(db,ident);job=None
    if row["job_id"]:
        job=db.execute(text("SELECT id,status,report_id,error_code FROM a4_report_jobs WHERE id=:id AND workspace_id=:w AND connection_id=:c AND case_id=:case"),
            p(w,c,a,case,report,id=row["job_id"])).mappings().one_or_none()
    return {"id":ident,"revision":row["revision"],"state":row["state"],"messages":notes,"suggested":suggested(row,original,notes),
        "proposal":row["proposal"],"proposal_hash":row["proposal_hash"],"job":dict(job) if job else None}
def purge_expired(engine):
    from sqlalchemy.orm import Session
    with Session(engine) as db:
        db.execute(text("""WITH selected AS (
            SELECT id FROM report_revision_threads WHERE retention_until<=now() AND state<>'expired'
            ORDER BY retention_until,id LIMIT 100 FOR UPDATE SKIP LOCKED
          ), erased AS (DELETE FROM report_revision_messages m USING selected s WHERE m.thread_id=s.id)
          UPDATE report_revision_threads t SET state='expired',proposal=NULL,proposal_hash=NULL
          FROM selected s WHERE t.id=s.id"""))
        db.commit()
