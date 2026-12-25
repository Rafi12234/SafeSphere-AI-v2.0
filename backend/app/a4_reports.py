"""SS-026 durable report preparation. No network under locks, no automatic paid retries."""
import json
from datetime import datetime,date,timezone
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
from uuid import uuid4
from types import SimpleNamespace
from sqlalchemy import text
from sqlalchemy.orm import Session
from fastapi.encoders import jsonable_encoder
from . import evidence,a4_provider,a1_provider,report_pdf
from .ai_results import digest
from .ai_costs import amount,calculate,canonical,quantities,_exceeds
from .policy_retrieval import search
from .policy_citations import candidate_citations,Citation,verify_all
from .media_storage import PrivateStorage,StorageError,report_storage_configured,storage_key,logical_key

def now():return datetime.now(timezone.utc)
def plain(value):return jsonable_encoder(value)
def dump(value):return json.dumps(value,ensure_ascii=False,allow_nan=False)

def retained(db,w,c,case,manifest):
    items,cursor=evidence.evidence_rows(db,w,c,case,limit=25)
    if cursor:raise ValueError("Case evidence exceeds bound")
    found={str(x["id"]):x for x in items}
    for row in manifest["evidence"]:
        current=found.get(row["id"])
        if not current or current["status"]!="available" or current["sha256"]!=row["sha256"]:
            raise ValueError("Evidence expired or changed integrity")
    citations=[]
    for item in manifest["citations"]:
        s=item["source"]
        citations.append(Citation(chunk_id=s["id"],version_id=s["version_id"],body_hash=s["body_hash"],
            start=item["quote_start"]-s["start_offset"],end=item["quote_end"]-s["start_offset"],quote=item["quote"]))
    if citations and verify_all(db,citations,date.fromisoformat(manifest["as_of"]),manifest["language"])["status"]!="verified_passages_only":
        raise ValueError("Policy source stale or unavailable; create new reviewed report")

def enqueue(db,w,c,actor,case,request,settings,*,commit=True):
    evidence.lock_scope(db,w,c)
    if not report_storage_configured(settings):raise ValueError("Private report storage unavailable")
    record=evidence.case_row(db,w,c,case)
    if not record or record["revision"]!=request["expected_revision"]:raise ValueError("Case changed or unavailable")
    if record["status"]=="closed":raise ValueError("Closed case")
    req_hash=digest([str(case),request])
    old=db.execute(text("""SELECT id,request_hash FROM a4_report_jobs WHERE workspace_id=:w AND connection_id=:c AND request_id=:rid"""),
        {"w":w,"c":c,"rid":request["request_id"]}).mappings().one_or_none()
    if old:
        if old["request_hash"]!=req_hash:raise ValueError("Request ID already used")
        return old["id"]
    if db.execute(text("SELECT EXISTS(SELECT 1 FROM a4_report_jobs WHERE case_id=:case AND status IN ('pending','submitted','ambiguous','rendering'))"),{"case":case}).scalar_one():
        raise ValueError("Existing report job needs completion or operator reconciliation")
    rows,_=evidence.evidence_rows(db,w,c,case,limit=25);selected=set(request["evidence_ids"])
    items=[plain(x) for x in rows if str(x["id"]) in selected]
    if not 1<=len(selected)<=10 or len(selected)!=len(request["evidence_ids"]) or len(items)!=len(selected) or any(x["status"]!="available" for x in items):
        raise ValueError("Select 1–10 retained evidence snapshots")
    asof=date.fromisoformat(request["as_of"])
    if asof>date.today():raise ValueError("Future incident date")
    policy={"status":"abstain_policy_disabled","citations":[]}
    if settings.ai_policy_enabled and request["query"].strip():
        policy=candidate_citations(db,search(db,request["query"],asof,request["language"],limit=4),asof,request["language"])
    manifest={"schema":"ss-a4-v1","case_id":str(case),"title":record["title"],"evidence":items,
        "as_of":request["as_of"],"language":request["language"],"query":request["query"],"policy_status":policy["status"],
        "citations":plain(policy["citations"]),"review_note":request["review_note"],"requested_action":request["requested_action"],
        "mode":request["mode"],"retention_until":min(x["retention_until"] for x in items)}
    if len(dump(manifest).encode())>450000:raise ValueError("Report manifest exceeds bound")
    approved=None;cap=Decimal(0)
    if request["mode"]=="ai":
        approved=a4_provider.approval(db,w,c,settings)
        if not approved:raise ValueError("Reviewed A4 model and owner transfer approval required")
        cap=amount(request["max_charge_usd"])
        if cap<=0:raise ValueError("Explicit paid report cap required")
        a4_provider.body_for(manifest,approved)
    ident=db.execute(text("""INSERT INTO a4_report_jobs(workspace_id,connection_id,case_id,actor_user_id,case_revision,
        request_id,request_hash,mode,input_manifest,input_hash,retention_until,approval_id,transfer_id,price_id,max_charge_usd)
        VALUES(:w,:c,:case,:actor,:rev,:rid,:rh,:mode,CAST(:manifest AS jsonb),:hash,:expiry,:a,:t,:p,:cap) RETURNING id"""),
        {"w":w,"c":c,"case":case,"actor":actor,"rev":record["revision"],"rid":request["request_id"],"rh":req_hash,"mode":request["mode"],
        "manifest":dump(manifest),"hash":digest(manifest),"expiry":manifest["retention_until"],"a":approved["approval_id"] if approved else None,
        "t":approved["transfer_id"] if approved else None,"p":approved["price_id"] if approved else None,"cap":cap}).scalar_one()
    evidence.audit(db,w,actor,"report_requested",case,job_id=str(ident),mode=request["mode"])
    if commit:db.commit()
    return ident

def _scope(db,row):
    evidence.lock_scope(db,row["workspace_id"],row["connection_id"])
    if not db.execute(text("""SELECT EXISTS(SELECT 1 FROM workspace_memberships m JOIN users u ON u.id=m.user_id WHERE m.workspace_id=:w AND m.user_id=:u
        AND m.role IN ('owner','admin') AND m.status='active' AND u.is_active)"""),{"w":row["workspace_id"],"u":row["actor_user_id"]}).scalar_one():
        raise ValueError("Report requester no longer authorized")
    case=evidence.case_row(db,row["workspace_id"],row["connection_id"],row["case_id"])
    if not case or case["revision"]!=row["case_revision"] or case["status"]=="closed" or row["retention_until"]<=now() or digest(row["input_manifest"])!=row["input_hash"]:
        raise ValueError("Case/retention/integrity fence changed")
    retained(db,row["workspace_id"],row["connection_id"],row["case_id"],row["input_manifest"])

def _update(db,ident,status,error=None):
    db.execute(text("""UPDATE a4_report_jobs SET status=:status,error_code=:error,lease_owner=NULL,lease_until=NULL,updated_at=now()
        WHERE id=:id"""),{"id":ident,"status":status,"error":error})

def claim(engine,settings,workspace=None,job=None):
    owner=uuid4().hex
    with Session(engine) as db:
        # A lost paid dispatch response cannot be safely repeated. Expired
        # submission latches are made visible as ambiguous holds, not retries.
        lost=db.execute(text("""SELECT id FROM a4_report_jobs WHERE status='submitted' AND lease_until<now()
            AND (CAST(:w AS uuid) IS NULL OR workspace_id=CAST(:w AS uuid))
            AND (CAST(:j AS uuid) IS NULL OR id=CAST(:j AS uuid)) ORDER BY created_at,id LIMIT 1 FOR UPDATE SKIP LOCKED"""),
            {"w":workspace,"j":job}).scalar_one_or_none()
        if lost:
            _update(db,lost,"ambiguous","submission_lease_expired");db.commit();return {"status":"ambiguous"}
        hint=db.execute(text("""SELECT id,workspace_id,connection_id FROM a4_report_jobs
            WHERE status IN ('pending','rendering') AND (lease_until IS NULL OR lease_until<now())
            AND (CAST(:w AS uuid) IS NULL OR workspace_id=CAST(:w AS uuid))
            AND (CAST(:j AS uuid) IS NULL OR id=CAST(:j AS uuid)) ORDER BY created_at,id LIMIT 1"""),
            {"w":workspace,"j":job}).mappings().one_or_none()
        if not hint:return None
        # Workspace lock ordering shared with ingestion and G3 spend.
        db.execute(text("SELECT id FROM workspaces WHERE id=:w FOR UPDATE"),{"w":hint["workspace_id"]})
        row=db.execute(text("""SELECT * FROM a4_report_jobs WHERE id=:id AND status IN ('pending','rendering')
            AND (lease_until IS NULL OR lease_until<now()) FOR UPDATE"""),{"id":hint["id"]}).mappings().one_or_none()
        if not row:return None
        row=dict(row)
        try:_scope(db,row)
        except ValueError:
            _update(db,row["id"],"failed","scope_or_retention_changed");db.commit();return {"status":"failed"}
        if row["status"]=="pending" and row["mode"]=="ai":
            approved=a4_provider.approval(db,row["workspace_id"],row["connection_id"],settings)
            if not approved or any(approved[k]!=row[k] for k in ("approval_id","transfer_id","price_id")):
                _update(db,row["id"],"failed","approval_changed");db.commit();return {"status":"failed"}
            body=a4_provider.body_for(row["input_manifest"],approved)
            units={"input_tokens":approved["max_input_tokens"],"cached_input_tokens":0,"output_tokens":approved["max_output_tokens"]}
            _,_,reserve=calculate(approved["rates"],units,approved["markup_eligible"])
            budget=db.execute(text("SELECT * FROM ai_workspace_budgets WHERE workspace_id=:w FOR UPDATE"),{"w":row["workspace_id"]}).mappings().one_or_none()
            if not budget or reserve>row["max_charge_usd"] or _exceeds(budget,delta_reserved=reserve):
                _update(db,row["id"],"failed","budget_blocked");db.commit();return {"status":"failed"}
            db.execute(text("UPDATE ai_workspace_budgets SET reserved_usd=reserved_usd+:v WHERE workspace_id=:w"),{"v":reserve,"w":row["workspace_id"]})
            db.execute(text("""UPDATE a4_report_jobs SET status='submitted',reserved_usd=:v,lease_owner=:owner,
                lease_until=now()+interval '10 minutes',updated_at=now() WHERE id=:id"""),{"v":reserve,"owner":owner,"id":row["id"]})
            db.commit();return {**row,"status":"submitted","lease_owner":owner,"approved":approved,"body":body}
        focus=row["focus"] or {"focus":["human_review","legal_review"],"evidence_ids":[e["id"] for e in row["input_manifest"]["evidence"]],"citation_ids":[]}
        db.execute(text("""UPDATE a4_report_jobs SET status='rendering',focus=CAST(:focus AS jsonb),lease_owner=:owner,
            lease_until=now()+interval '10 minutes',updated_at=now() WHERE id=:id"""),{"id":row["id"],"focus":dump(focus),"owner":owner})
        db.commit();return {**row,"status":"rendering","focus":focus,"lease_owner":owner}

def settle(engine,row,raw):
    # Even on authorization loss, actual incurred usage must be recorded.
    rid,units=a1_provider.decode_usage(raw,SimpleNamespace(model_id=row["approved"]["model_id"]))
    direct,markup,total=calculate(row["approved"]["rates"],units,row["approved"]["markup_eligible"])
    try:focus=a4_provider.validate(a1_provider.structured_output(raw),row["input_manifest"])
    except (ValueError,TypeError,KeyError,AttributeError):focus=None
    with Session(engine) as db:
        db.execute(text("SELECT id FROM workspaces WHERE id=:w FOR UPDATE"),{"w":row["workspace_id"]})
        current=db.execute(text("SELECT * FROM a4_report_jobs WHERE id=:id FOR UPDATE"),{"id":row["id"]}).mappings().one()
        if current["status"]!="submitted" or current["lease_owner"]!=row["lease_owner"]:raise ValueError("Report receipt fence")
        if db.execute(text("SELECT EXISTS(SELECT 1 FROM ai_cost_events WHERE provider='openai' AND provider_request_id=:r)"),{"r":rid}).scalar_one():
            raise ValueError("Duplicate provider receipt")
        db.execute(text("""INSERT INTO ai_report_cost_events(job_id,price_id,provider_request_id,units,direct_usd,markup_usd,total_usd)
            VALUES(:id,:price,:rid,CAST(:units AS jsonb),:direct,:markup,:total)"""),{"id":row["id"],"price":current["price_id"],"rid":rid,
            "units":dump(canonical(quantities(units))),"direct":direct,"markup":markup,"total":total})
        db.execute(text("""UPDATE ai_workspace_budgets SET reserved_usd=reserved_usd-:reserve,spent_usd=spent_usd+:total
            WHERE workspace_id=:w"""),{"reserve":current["reserved_usd"],"total":total,"w":row["workspace_id"]})
        db.execute(text("UPDATE a4_report_jobs SET reserved_usd=0 WHERE id=:id"),{"id":row["id"]})
        if total>current["max_charge_usd"] or total>current["reserved_usd"]:
            focus=None;_update(db,row["id"],"failed","actual_usage_exceeded_reservation")
        elif focus is None:_update(db,row["id"],"failed","invalid_provider_output")
        else:
            db.execute(text("""UPDATE a4_report_jobs SET status='rendering',focus=CAST(:focus AS jsonb),
                lease_owner=NULL,lease_until=NULL,updated_at=now() WHERE id=:id"""),{"focus":dump(focus),"id":row["id"]})
        db.commit()
    return "rendering" if focus is not None else "failed"

def report_key(w,c,report,hash):
    return f"workspaces/{w}/connections/{c}/reports/{report}/{hash}.pdf"

def valid_report_key(key,w,c,report,hash):
    return logical_key(key)==report_key(w,c,report,hash)

def read_pdf(store,key,hash,size):
    stream=store.open_verified(key,hash,size,"application/pdf")
    try:
        raw=stream.read(size+1)
        if len(raw)!=size or sha256(raw).hexdigest()!=hash or not raw.startswith(b"%PDF-"):raise StorageError("PDF integrity mismatch")
        return raw
    finally:stream.close()

def render_job(engine,settings,row,*,storage_factory=PrivateStorage):
    with Session(engine) as db:
        db.execute(text("SELECT id FROM workspaces WHERE id=:w FOR UPDATE"),{"w":row["workspace_id"]})
        current=db.execute(text("SELECT * FROM a4_report_jobs WHERE id=:id AND status='rendering' AND lease_owner=:owner FOR UPDATE"),
            {"id":row["id"],"owner":row["lease_owner"]}).mappings().one_or_none()
        if not current:return "lost"
        try:_scope(db,current)
        except ValueError:_update(db,row["id"],"failed","scope_or_retention_changed");db.commit();return "failed"
        # Allocate monotonically using the case lock; only one rendering job
        # may publish a version for this case at a time.
        db.execute(text("SELECT id FROM evidence_cases WHERE id=:c FOR UPDATE"),{"c":row["case_id"]})
        version=db.execute(text("SELECT coalesce(max(version_number),0)+1 FROM report_versions WHERE case_id=:c"),{"c":row["case_id"]}).scalar_one()
        manifest={**current["input_manifest"],"report_id":str(current["report_id"]),"version":version,
            "generated_at":current["created_at"].isoformat(),"input_hash":current["input_hash"],
            "focus":current["focus"]["focus"],"a4_selection":current["focus"],"renderer":report_pdf.RENDERER}
        # Store the stable version in the job before network; subsequent retry
        # may only render identical bytes or require operator recovery.
        db.commit()
    try:
        raw=report_pdf.render(manifest);hash=sha256(raw).hexdigest();size=len(raw)
        key=storage_key(settings,report_key(row["workspace_id"],row["connection_id"],row["report_id"],hash))
        with Session(engine) as db:
            db.execute(text("SELECT id FROM workspaces WHERE id=:w FOR UPDATE"),{"w":row["workspace_id"]})
            current=db.execute(text("SELECT * FROM a4_report_jobs WHERE id=:id AND status='rendering' AND lease_owner=:owner FOR UPDATE"),
                {"id":row["id"],"owner":row["lease_owner"]}).mappings().one_or_none()
            if not current:return "lost"
            _scope(db,current)
            if current["pdf_sha256"] and (current["pdf_sha256"],current["pdf_key"],current["pdf_size"])!=(hash,key,size):
                raise ValueError("Rendered document differs from prior attempt")
            db.execute(text("UPDATE a4_report_jobs SET pdf_key=:key,pdf_sha256=:hash,pdf_size=:size WHERE id=:id"),
                {"key":key,"hash":hash,"size":size,"id":row["id"]});db.commit()
        store=storage_factory(settings);store.put_verified(key,BytesIO(raw),hash,size,"application/pdf")
        read_pdf(store,key,hash,size)
        with Session(engine) as db:
            db.execute(text("SELECT id FROM workspaces WHERE id=:w FOR UPDATE"),{"w":row["workspace_id"]})
            current=db.execute(text("SELECT * FROM a4_report_jobs WHERE id=:id AND status='rendering' AND lease_owner=:owner FOR UPDATE"),
                {"id":row["id"],"owner":row["lease_owner"]}).mappings().one_or_none()
            if not current:return "lost"
            _scope(db,current)
            db.execute(text("SELECT id FROM evidence_cases WHERE id=:c FOR UPDATE"),{"c":row["case_id"]})
            latest=db.execute(text("SELECT coalesce(max(version_number),0)+1 FROM report_versions WHERE case_id=:c"),{"c":row["case_id"]}).scalar_one()
            if latest!=version:raise ValueError("Concurrent report version changed")
            # A new immutable version supersedes earlier review decisions.
            db.execute(text("""UPDATE report_versions SET status='superseded'
                WHERE case_id=:case AND workspace_id=:w AND connection_id=:c AND status<>'superseded'"""),
                {"case":row["case_id"],"w":row["workspace_id"],"c":row["connection_id"]})
            db.execute(text("""INSERT INTO report_versions(id,workspace_id,case_id,connection_id,report_job_id,version_number,
                report_body,document_storage_key,document_sha256,document_size,status,created_by,report_manifest,manifest_hash,retention_until)
                VALUES(:report,:w,:case,:c,:job,:version,:body,:key,:hash,:size,'pending_review',:actor,CAST(:manifest AS jsonb),:mh,:expiry)"""),
                {"report":row["report_id"],"w":row["workspace_id"],"case":row["case_id"],"c":row["connection_id"],"job":row["id"],"version":version,
                "body":"Evidence-grounded draft; human review required","key":key,"hash":hash,"size":size,"actor":row["actor_user_id"],
                "manifest":dump(manifest),"mh":digest(manifest),"expiry":current["retention_until"]})
            _update(db,row["id"],"ready")
            evidence.audit(db,row["workspace_id"],row["actor_user_id"],"report_created",row["case_id"],report_id=str(row["report_id"]),sha256=hash)
            db.commit()
        return "ready"
    except (ValueError,StorageError,OSError,RuntimeError,ImportError,KeyError,TypeError):
        with Session(engine) as db:
            # No paid retry. Preserve known object descriptor for operator cleanup.
            db.execute(text("""UPDATE a4_report_jobs SET status='failed',error_code='render_or_storage_failed',lease_owner=NULL,lease_until=NULL
                WHERE id=:id AND lease_owner=:owner AND status='rendering'"""),{"id":row["id"],"owner":row["lease_owner"]});db.commit()
        return "failed"

def process_one(engine,settings,workspace=None,job=None,*,client_factory=None,storage_factory=PrivateStorage):
    if not settings.ai_reports_enabled:return "disabled"
    row=claim(engine,settings,workspace,job)
    if not row:return "idle"
    if row["status"] in ("failed","ambiguous"):return row["status"]
    if row["status"]=="submitted":
        try:
            raw=a1_provider.send_request(settings,row["body"],row["id"],client_factory=client_factory)
            return settle(engine,row,raw)
        except Exception:
            with Session(engine) as db:
                db.execute(text("""UPDATE a4_report_jobs SET status='ambiguous',error_code='unconfirmed_provider_usage',
                    lease_owner=NULL,lease_until=NULL WHERE id=:id AND status='submitted' AND lease_owner=:owner"""),
                    {"id":row["id"],"owner":row["lease_owner"]});db.commit()
            return "ambiguous"
    return render_job(engine,settings,row,storage_factory=storage_factory)

def main():
    import argparse,time
    from uuid import UUID
    from .db import get_engine
    from .config import get_settings
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("--workspace",type=UUID);p.add_argument("--once",action="store_true");args=p.parse_args()
    settings=get_settings()
    if not settings.ai_reports_enabled:raise SystemExit("A4 worker disabled")
    from .ops import heartbeat
    while True:
        from .revisions import purge_expired
        if settings.ai_revisions_enabled:purge_expired(get_engine())
        outcome=process_one(get_engine(),settings,args.workspace)
        heartbeat(get_engine(),settings,'a4',error=outcome=='failed')
        if args.once:print(outcome);return
        if outcome in ("idle","disabled"):time.sleep(2)
if __name__=="__main__":main()
