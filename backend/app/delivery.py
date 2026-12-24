"""SS-033 exact manual-export package; no official provider or automated delivery."""
from datetime import datetime,timezone
import json
from sqlalchemy import text
from fastapi import HTTPException
from . import evidence,reports_api,a4_reports
from .ai_results import digest
from .models import AuditLog
from .auth import current_user,current_user_response
from .security import session_identity,verify_password

def now():return datetime.now(timezone.utc)
def scope(db,request,case):
    actor,w,c=reports_api.case_scope(db,request,case,True)
    user,sid=session_identity(request)
    if actor!=user:raise HTTPException(401,"Session changed")
    return actor,w,c,sid
def lock(db,w,c):
    try:evidence.lock_scope(db,w,c)
    except ValueError:raise HTTPException(409,"Authorized Page or retention changed") from None
def args(w,c,a,case,report,**kw):return {"w":w,"c":c,"a":a,"case":case,"report":report,**kw}
def latest(db,w,c,case,report):
    r=reports_api.report_record(db,w,c,case,report)
    rec=evidence.case_row(db,w,c,case)
    latest_id=db.execute(text("""SELECT id FROM report_versions WHERE workspace_id=:w AND connection_id=:c AND case_id=:case
        ORDER BY version_number DESC LIMIT 1"""),{"w":w,"c":c,"case":case}).scalar_one_or_none()
    if latest_id!=report or r["status"]!="approved" or rec["status"]=="closed":raise HTTPException(409,"Latest internally reviewed open report required")
    return r,rec
def audit(db,w,a,kind,case,**meta):
    evidence.audit(db,w,a,"package_"+kind,case,**meta)
def prepare(db,w,c,a,case,report,request):
    lock(db,w,c)
    r,rec=latest(db,w,c,case,report)
    if (r["document_sha256"],r["manifest_hash"],rec["revision"])!=(request["expected_sha256"],request["expected_manifest_hash"],request["expected_case_revision"]):
        raise HTTPException(409,"Report or case changed")
    recipient=request["recipient"].strip()
    if not recipient:raise HTTPException(422,"Intended recipient label required")
    rh=digest(request)
    old=db.execute(text("""SELECT id,request_hash FROM report_delivery_packages WHERE workspace_id=:w AND connection_id=:c
        AND actor_user_id=:a AND request_id=:rid"""),args(w,c,a,case,report,rid=request["request_id"])).mappings().one_or_none()
    if old:
        if old["request_hash"]!=rh:raise HTTPException(409,"Request ID reused")
        return old["id"]
    manifest={"schema":"ss-manual-export-v1","channel":"manual_export","recipient_label":recipient,
        "recipient_verified":False,"case_id":str(case),"case_revision":rec["revision"],"report_id":str(report),
        "version":r["version_number"],"document_sha256":r["document_sha256"],"document_bytes":r["document_size"],
        "report_manifest_hash":r["manifest_hash"],"attachments":[],"attachment_manifest_hash":digest([])}
    ph=digest(manifest)
    ident=db.execute(text("""INSERT INTO report_delivery_packages(workspace_id,connection_id,case_id,report_id,actor_user_id,
        request_id,request_hash,case_revision,package_manifest,package_hash,expires_at)
        VALUES(:w,:c,:case,:report,:a,:rid,:rh,:revision,CAST(:m AS jsonb),:h,least(:retention,now()+interval '24 hours')) RETURNING id"""),
        args(w,c,a,case,report,rid=request["request_id"],rh=rh,revision=rec["revision"],m=json.dumps(manifest,ensure_ascii=False),h=ph,retention=r["retention_until"])).scalar_one()
    audit(db,w,a,"prepared",case,package_id=str(ident),package_hash=ph);db.commit();return ident
def package(db,w,c,a,case,report,ident,*,write=False):
    row=db.execute(text("""SELECT * FROM report_delivery_packages WHERE id=:id AND workspace_id=:w AND connection_id=:c
        AND case_id=:case AND report_id=:report AND actor_user_id=:a"""+(" FOR UPDATE" if write else "")),
        args(w,c,a,case,report,id=ident)).mappings().one_or_none()
    if not row:raise HTTPException(404,"Package unavailable")
    if digest(row["package_manifest"])!=row["package_hash"]:raise HTTPException(409,"Package integrity failure")
    return dict(row)
def exact(db,row,expected):
    if row["expires_at"]<=now() or row["package_hash"]!=expected:raise HTTPException(409,"Package expired or changed")
    r,rec=latest(db,row["workspace_id"],row["connection_id"],row["case_id"],row["report_id"])
    m=row["package_manifest"]
    if (rec["revision"],r["document_sha256"],r["manifest_hash"],r["document_size"])!=(row["case_revision"],m["document_sha256"],m["report_manifest_hash"],m["document_bytes"]):
        raise HTTPException(409,"Exact package changed")
    if m["attachments"] or m["channel"]!="manual_export" or m["attachment_manifest_hash"]!=digest([]):
        raise HTTPException(409,"Unsupported package")
    return r
def reserve_stepup(db,w,c,a,case,ident,request,password):
    # Serialize attempt accounting and release DB locks before password hashing.
    lock(db,w,c)
    current_user(db,request)
    count=db.execute(text("""SELECT count(*) FROM (SELECT 1 FROM audit_logs WHERE workspace_id=:w AND actor_user_id=:a
        AND event_type='delivery.stepup_attempt' AND created_at>now()-interval '15 minutes' LIMIT 5) q"""),{"w":w,"a":a}).scalar_one()
    if count>=5:raise HTTPException(429,"Too many approval attempts; try later")
    u=current_user(db,request);hashed=u.password_hash
    db.add(AuditLog(workspace_id=w,actor_user_id=a,event_type="delivery.stepup_attempt",object_type="evidence_case",object_id=case,metadata_json={"package_id":str(ident)}))
    db.commit()
    try:valid=verify_password(password,hashed)
    except Exception:valid=False
    if not valid:raise HTTPException(403,"Step-up authentication failed")
    db.expire_all()
    return hashed
def approve(db,w,c,a,sid,case,report,ident,expected,password,request):
    row=package(db,w,c,a,case,report,ident);exact(db,row,expected)
    hashed=reserve_stepup(db,w,c,a,case,ident,request,password)
    lock(db,w,c)
    again=scope(db,request,case)
    if again!=(a,w,c,sid) or current_user(db,request).password_hash!=hashed:raise HTTPException(409,"Authentication changed")
    row=package(db,w,c,a,case,report,ident,write=True);exact(db,row,expected)
    db.execute(text("UPDATE report_package_approvals SET revoked_at=now() WHERE package_id=:id AND revoked_at IS NULL"),{"id":ident})
    appr=db.execute(text("""INSERT INTO report_package_approvals(package_id,package_hash,actor_user_id,session_id,consent,expires_at)
        VALUES(:id,:hash,:a,:sid,true,least(:expiry,now()+interval '15 minutes')) RETURNING id"""),
        {"id":ident,"hash":expected,"a":a,"sid":sid,"expiry":row["expires_at"]}).scalar_one()
    audit(db,w,a,"approved",case,package_id=str(ident),approval_id=str(appr),package_hash=expected)
    db.commit();return appr
def approval(db,row,ident,sid,*,active=True):
    result=db.execute(text("""SELECT * FROM report_package_approvals WHERE id=:id AND package_id=:p AND package_hash=:h
        AND actor_user_id=:a"""),{"id":ident,"p":row["id"],"h":row["package_hash"],"a":row["actor_user_id"]}).mappings().one_or_none()
    if not result:raise HTTPException(404,"Approval unavailable")
    if active and (result["session_id"]!=sid or result["expires_at"]<=now() or result["revoked_at"] is not None):
        raise HTTPException(409,"Approval expired, revoked or belongs to another session")
    return result
def revoke(db,w,c,a,sid,case,report,ident,expected,approval_id):
    lock(db,w,c);row=package(db,w,c,a,case,report,ident,write=True)
    if row["package_hash"]!=expected:raise HTTPException(409,"Package changed")
    appr=approval(db,row,approval_id,sid,active=False)
    if appr["revoked_at"] is None:
        db.execute(text("UPDATE report_package_approvals SET revoked_at=now() WHERE id=:id AND revoked_at IS NULL"),{"id":approval_id})
        audit(db,w,a,"revoked",case,package_id=str(ident),approval_id=str(approval_id))
    db.commit()
def export_fence(db,w,c,a,sid,case,report,ident,expected,approval_id):
    lock(db,w,c);row=package(db,w,c,a,case,report,ident,write=True);r=exact(db,row,expected)
    approval(db,row,approval_id,sid)
    return row,r
def export_receipt(db,row,approval_id,request_id):
    old=db.execute(text("SELECT * FROM report_package_receipts WHERE package_id=:id AND request_id=:r"),
        {"id":row["id"],"r":request_id}).mappings().one_or_none()
    if old:
        if old["event_type"]!="export_prepared" or old["approval_id"]!=approval_id:raise HTTPException(409,"Request ID reused")
        return old["id"]
    rid=db.execute(text("""INSERT INTO report_package_receipts(package_id,approval_id,actor_user_id,request_id,event_type)
        VALUES(:id,:approval,:actor,:r,'export_prepared') RETURNING id"""),
        {"id":row["id"],"approval":approval_id,"actor":row["actor_user_id"],"r":request_id}).scalar_one()
    audit(db,row["workspace_id"],row["actor_user_id"],"export_prepared",row["case_id"],package_id=str(row["id"]),receipt_id=str(rid),package_hash=row["package_hash"])
    return rid
def record_receipt(db,w,c,a,case,report,ident,request):
    lock(db,w,c);row=package(db,w,c,a,case,report,ident,write=True)
    reports_api.report_record(db,w,c,case,report)
    if row["package_hash"]!=request["expected_package_hash"]:raise HTTPException(409,"Package changed")
    old=db.execute(text("SELECT * FROM report_package_receipts WHERE package_id=:id AND request_id=:r"),{"id":ident,"r":request["request_id"]}).mappings().one_or_none()
    if old:
        if (old["event_type"],old["external_reference"],old["note"])!=(request["event_type"],request["external_reference"],request["note"]):raise HTTPException(409,"Request ID reused")
        return old["id"]
    previous={x for x in db.execute(text("SELECT DISTINCT event_type FROM report_package_receipts WHERE package_id=:id"),{"id":ident}).scalars()}
    if "export_prepared" not in previous or (request["event_type"]=="user_reported_acknowledged" and "user_reported_submitted" not in previous):
        raise HTTPException(409,"Record export and submission first")
    rid=db.execute(text("""INSERT INTO report_package_receipts(package_id,actor_user_id,request_id,event_type,external_reference,note)
        VALUES(:id,:a,:r,:event,:ref,:note) RETURNING id"""),
        {"id":ident,"a":a,"r":request["request_id"],"event":request["event_type"],"ref":request["external_reference"],"note":request["note"]}).scalar_one()
    audit(db,w,a,"user_reported_receipt",case,package_id=str(ident),receipt_id=str(rid),event_type=request["event_type"])
    db.commit();return rid
def read(db,row,sid):
    # History never proves official acceptance; approval validity is rechecked at export.
    appro=db.execute(text("""SELECT id,approved_at,expires_at,revoked_at,session_id FROM report_package_approvals WHERE package_id=:id
        ORDER BY approved_at DESC LIMIT 1"""),{"id":row["id"]}).mappings().one_or_none()
    receipts=[dict(x) for x in db.execute(text("""SELECT id,event_type,external_reference,note,created_at FROM report_package_receipts
        WHERE package_id=:id ORDER BY created_at DESC LIMIT 25"""),{"id":row["id"]}).mappings().all()]
    result={"id":row["id"],"package_hash":row["package_hash"],"manifest":row["package_manifest"],"expires_at":row["expires_at"],"receipts":receipts}
    if appro:
        result["approval"]={k:v for k,v in appro.items() if k!="session_id"}
        result["approval"]["active_in_session"]=appro["session_id"]==sid and appro["revoked_at"] is None and appro["expires_at"]>now()
    else:result["approval"]=None
    return result
