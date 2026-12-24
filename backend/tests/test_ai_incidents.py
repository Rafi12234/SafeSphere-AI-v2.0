"""Offline real-profile incident projection and human review tests."""
import os
from datetime import datetime,timezone
from types import SimpleNamespace
from urllib.parse import urlsplit
from uuid import uuid4,UUID
import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from cryptography.fernet import Fernet
from app import ai_incidents,incidents_api,evidence_api,reports_api,a4_reports,a4_provider,revisions_api,delivery_api
from app.ai_results import digest,commit_result
from app.ai_text import prepare_text_stage
from app.ai_costs import reserve_call,mark_submitted,settle_usage
from app.comment_versions import persist_page
from app.batch_boundary import insert_batch
from app.processing_queue import claim_task
from app.run_orchestrator import reconcile_run
from app.config import get_settings
from app.db import get_engine
from app.models import CommentIngestionJob,SocialPost
from test_ingestion_integration import account,fixture_page,ORIGIN
from test_ai_results import output

def test_group_scope_unknown_and_week():
    w,c,a,x,y=uuid4(),uuid4(),uuid4(),uuid4(),uuid4()
    stamp=datetime(2026,12,12,tzinfo=timezone.utc)
    key=lambda comment,author,category="harassment",scope=w:ai_incidents.group_identity(scope,c,comment,author,category,stamp)[0]
    assert key(x,a)==key(y,a)
    assert key(x,None)!=key(y,None)
    assert key(x,a,"uncertain")!=key(y,a,"uncertain")
    assert key(x,a,scope=uuid4())!=key(x,a)

@pytest.mark.skipif(os.getenv("SAFESPHERE_RUN_DB_TESTS")!="1",reason="Disposable PostgreSQL required")
def test_incident_groups_current_receipts_and_review(monkeypatch,tmp_path):
    exercise_cases_and_reports(monkeypatch,tmp_path)

def exercise_cases_and_reports(monkeypatch,tmp_path,real_storage=False):
    url=urlsplit(os.environ["DATABASE_URL"])
    assert url.hostname in ("localhost","127.0.0.1") and url.username==("safesphere_media_ci" if real_storage else "safesphere_ci")
    settings=get_settings().model_copy(update={"facebook_token_encryption_key":Fernet.generate_key().decode(),"ai_incidents_enabled":True,"ai_evidence_enabled":True})
    monkeypatch.setattr(incidents_api,"get_settings",lambda:settings)
    monkeypatch.setattr(evidence_api,"get_settings",lambda:settings)
    settings=settings.model_copy(update={"ai_reports_enabled":True,"ai_revisions_enabled":True,"ai_delivery_enabled":True,"ai_a4_enabled":True,"ai_a4_data_transfer_approved":True,
        "ai_openai_api_key":"fixture-key","media_storage_enabled":True,"media_s3_endpoint":"http://127.0.0.1:9000",
        "media_s3_allow_local_http":True,"media_s3_bucket":"safesphere-a4-ci","media_s3_access_key":"media-ci-access","media_s3_secret_key":"media-ci-secret-only"})
    from app.media_storage import PrivateStorage,StorageError
    from io import BytesIO
    from hashlib import sha256
    import subprocess,json,httpx
    from decimal import Decimal
    class MemoryStorage:
        def __init__(self):self.objects={}
        def put_verified(self,key,source,hash,size,mime):
            raw=source.read();assert len(raw)==size and sha256(raw).hexdigest()==hash
            self.objects[key]=raw
        def open_verified(self,key,hash,size,mime):
            if key not in self.objects:raise StorageError("Missing fixture")
            return BytesIO(self.objects[key])
    store=PrivateStorage(settings) if real_storage else MemoryStorage()
    if real_storage:store.client.create_bucket(Bucket=store.bucket)
    monkeypatch.setattr(reports_api,"get_settings",lambda:settings)
    monkeypatch.setattr(revisions_api,"get_settings",lambda:settings)
    monkeypatch.setattr(delivery_api,"get_settings",lambda:settings)
    monkeypatch.setattr(delivery_api,"PrivateStorage",lambda _:store)
    monkeypatch.setattr(reports_api,"PrivateStorage",lambda _:store)
    client,w=account();other,ow=account()
    c,p=fixture_page(w,settings);p2=uuid4()
    engine=get_engine();now=datetime.now(timezone.utc)
    with Session(engine) as db:
        db.execute(text("UPDATE social_connections SET retention_days=7 WHERE id=:c"),{"c":c});db.commit()
    try:
        with Session(engine) as db:
            db.add(SocialPost(id=p2,workspace_id=w,connection_id=c,provider_post_id="fixture-second-"+uuid4().hex,is_demo=False))
            db.flush()
            model=db.execute(text("""INSERT INTO model_registry(provider,model_id,revision,stage,capability_key,
                verification_source,verified_at,enabled) VALUES('ci-fixture',:name,'1','text',:key,'synthetic only',now(),true)
                RETURNING id"""),{"name":str(uuid4()),"key":digest("incident-fixture")}).scalar_one()
            price=db.execute(text("""INSERT INTO ai_price_catalog(model_revision_id,mode,currency,rates,markup_eligible,
                source,effective_at,verified_at) VALUES(:m,'online','USD','{"input_tokens":"0.01"}',true,
                'synthetic only',now(),now()) RETURNING id"""),{"m":model}).scalar_one()
            db.execute(text("INSERT INTO ai_workspace_budgets(workspace_id,cap_usd,approved_at) VALUES(:w,10,now())"),{"w":w})
            db.commit()
        def analyze(post,records):
            with Session(engine) as db:
                members=persist_page(db,SimpleNamespace(workspace_id=w,connection_id=c,post_id=post),records,now).members
                job=CommentIngestionJob(workspace_id=w,connection_id=c,post_id=post,execution_kind="analysis",
                    sync_mode="history",status="awaiting_analysis",pages_fetched=1)
                db.add(job);db.flush();j=job.id
                args={"w":w,"c":c,"p":post,"j":j,"m":model,"key":digest("fixture")}
                db.execute(text("""INSERT INTO analysis_runs(job_id,workspace_id,connection_id,post_id,profile,
                    configuration_key,status,budget_approved) VALUES(:j,:w,:c,:p,'real',:key,'active',true)"""),args)
                db.execute(text("""INSERT INTO analysis_run_models(job_id,stage,model_revision_id,prompt_key,policy_key,extractor_key)
                    VALUES(:j,'text',:m,:key,:key,:key)"""),args)
                db.execute(text("""INSERT INTO ai_run_budgets(job_id,workspace_id,connection_id,post_id,cap_usd,approved_at)
                    VALUES(:j,:w,:c,:p,10,now())"""),args)
                insert_batch(db,job,members,now,lane="history",page_number=1)
                db.commit()
            for _ in members:
                task=claim_task(engine,"text",workspace_id=w,job_id=j,real_only=True)
                ident,prepared=prepare_text_stage(engine,task["id"],task["lease_owner"])
                rid=reserve_call(engine,ident,task["lease_owner"],price_id=price,max_units={"input_tokens":10})
                assert mark_submitted(engine,ident,task["lease_owner"],rid)
                event=settle_usage(engine,w,rid,provider_request_id=str(uuid4()),actual_units={"input_tokens":5})
                value=output(ident.comment_id,ident.content_version,primary_label="harassment",labels=["harassment"],
                    severity="medium",requires_review=True,target_type="individual",speech_context="direct_abuse",
                    evidence_spans=[{"start":0,"end":len(prepared.text),"quote":prepared.text}])
                assert commit_result(engine,ident,task["lease_owner"],value,cost_event_id=event)
            assert reconcile_run(engine,j)==1
            return members
        def record(key,author=None):
            return {"id":key,"message":"Synthetic hostile fixture","author_name":"Same name","author_provider_id":author}
        m1=analyze(p,[record("a","author-1"),record("b","author-2"),record("c")])
        m2=analyze(p2,[record("d","author-1"),record("e")])
        for _ in range(5):
            assert ai_incidents.process_one(engine,workspace_id=w)
        assert not ai_incidents.process_one(engine,workspace_id=w)
        data=client.get("/incidents").json()
        assert sorted(g["current_count"] for g in data["groups"])==[1,1,1,2]
        group=next(g for g in data["groups"] if g["current_count"]==2)
        g=group["id"]
        assert other.get(f"/incidents/{g}").status_code==404
        detail=client.get(f"/incidents/{g}").json()
        assert len(detail["evidence"])==2 and {e["post_id"] for e in detail["evidence"]}=={str(p),str(p2)}
        assert all(e["status"]=="current" for e in detail["evidence"])
        # Local hackathon auto-drafts: opt in only the first completed run;
        # the other post has the same author group but must not enter its PDF.
        from app import hackathon_report_worker
        from app.models import AuditLog
        local_settings=settings.model_copy(update={"safesphere_profile":"hackathon","ai_real_provider":"gemini_paid","gemini_paid_project_confirmed":True})
        with Session(engine) as db:
            owner=db.execute(text("SELECT user_id FROM workspace_memberships WHERE workspace_id=:w AND role='owner'"),{"w":w}).scalar_one()
            run=db.execute(text("SELECT job_id,status FROM analysis_runs WHERE workspace_id=:w AND post_id=:p"),{"w":w,"p":p}).mappings().one()
            assert run["status"]=="completed"
            run_id=run["job_id"]
            db.execute(text("UPDATE comment_ingestion_jobs SET created_by=:u WHERE id=:j"),{"u":owner,"j":run_id})
            db.add(AuditLog(workspace_id=w,actor_user_id=owner,event_type="analysis.run_created",object_type="social_post",object_id=p,
                metadata_json={"job_id":str(run_id),"hackathon_auto_report":True}))
            db.commit()
        assert [hackathon_report_worker.process_one(engine,local_settings,workspace=w) for _ in range(3)]==["queued"]*3
        assert hackathon_report_worker.process_one(engine,local_settings,workspace=w)=="done"
        assert hackathon_report_worker.process_one(engine,local_settings,workspace=w)=="idle"
        with Session(engine) as db:
            auto=hackathon_report_worker.status(db,w,run_id)
            assert auto["queued"]==3 and auto["state"]=="rendering" and auto["skipped"]==0
            auto_jobs=db.execute(text("""SELECT id,case_id,input_manifest FROM a4_report_jobs WHERE workspace_id=:w
                AND case_id IN (SELECT (metadata->>'case_id')::uuid FROM audit_logs WHERE workspace_id=:w
                    AND event_type='analysis.hackathon_drafts_queued' AND metadata->>'job_id'=:j)"""),{"w":w,"j":str(run_id)}).mappings().all()
            assert len(auto_jobs)==3
            for auto_job in auto_jobs:
                assert len(auto_job["input_manifest"]["evidence"])==1
                assert auto_job["input_manifest"]["evidence"][0]["manifest"]["post_id"]==str(p)
                assert auto_job["input_manifest"]["evidence"][0]["manifest"]["author_display_name"]=="Same name"
            auto_job=auto_jobs[0]
        assert a4_reports.process_one(engine,local_settings,w,auto_job["id"],storage_factory=lambda _:store)=="ready"
        auto_versions=client.get("/evidence-cases/"+str(auto_job["case_id"])+"/reports").json()["versions"]
        assert auto_versions[0]["status"]=="pending_review"
        # Existing manual case review remains unchanged.
        body={"expected_version":group["review_version"],"state":"under_review","reason":"Inspect exact fixture evidence"}
        reviewed=client.post(f"/incidents/{g}/review",json=body,headers={"Origin":ORIGIN})
        assert reviewed.status_code==200,reviewed.text
        assert client.post(f"/incidents/{g}/review",json=body,headers={"Origin":ORIGIN}).status_code==409
        confirmed=client.post(f"/incidents/{g}/review",json={"expected_version":reviewed.json()["review_version"],
            "state":"confirmed","reason":"Human fixture review"},headers={"Origin":ORIGIN})
        assert confirmed.status_code==200
        request={"request_id":str(uuid4()),"group_id":g,"expected_version":confirmed.json()["review_version"],
            "title":"Selected synthetic evidence","items":[{k:e[k] for k in ("comment_id","content_version","result_id")} for e in detail["evidence"]]}
        created=client.post("/evidence-cases",json=request,headers={"Origin":ORIGIN})
        assert created.status_code==200,created.text
        case=created.json()["id"]
        assert client.post("/evidence-cases",json=request,headers={"Origin":ORIGIN}).json()["id"]==case
        assert other.get("/evidence-cases/"+case).status_code==404
        snapshot=client.get("/evidence-cases/"+case).json()
        assert len(snapshot["items"])==2
        assert all(i["sha256"]==digest(i["manifest"]) for i in snapshot["items"])
        # Local report: real Bengali PDF rendering with private storage protocol
        # in the S3 workflow; exact hash and cross-tenant refusal.
        report_request={"request_id":str(uuid4()),"expected_revision":1,"evidence_ids":[i["id"] for i in snapshot["items"]],
            "as_of":now.date().isoformat(),"language":"bn","review_note":"বাংলা পরীক্ষা <script>not markup</script>",
            "requested_action":"Human review only","mode":"local"}
        path="/evidence-cases/"+case+"/reports"
        assert client.get(path).json()["a4_available"] is False
        queued=client.post(path,json=report_request,headers={"Origin":ORIGIN})
        assert queued.status_code==200,queued.text
        jid=UUID(queued.json()["job_id"])
        assert client.post(path,json=report_request,headers={"Origin":ORIGIN}).json()["job_id"]==str(jid)
        assert a4_reports.process_one(engine,settings,w,jid,storage_factory=lambda _:store)=="ready"
        versions=client.get(path).json()["versions"];first=versions[0]
        url=path+"/"+first["id"]
        downloaded=client.get(url+"/pdf")
        assert downloaded.status_code==200,downloaded.text[:200] if downloaded.status_code!=200 else ""
        assert downloaded.content.startswith(b"%PDF-") and sha256(downloaded.content).hexdigest()==first["document_sha256"]
        assert other.get(url+"/pdf").status_code==404
        doc=tmp_path/"report.pdf";doc.write_bytes(downloaded.content)
        fonts=subprocess.run(["pdffonts",str(doc)],check=True,capture_output=True,text=True).stdout
        assert "Bengali" in fonts and "yes" in fonts
        extracted=subprocess.run(["pdftotext",str(doc),"-"],check=True,capture_output=True,text=True).stdout
        assert "Human review only" in extracted and "Evidence report" in extracted
        if real_storage:
            with Session(engine) as db:
                key=db.execute(text("SELECT document_storage_key FROM report_versions WHERE id=:id"),{"id":first["id"]}).scalar_one()
            assert httpx.get(settings.media_s3_endpoint+"/"+store.bucket+"/"+key,timeout=5).status_code==403
        review_payload={"expected_sha256":first["document_sha256"],"expected_manifest_hash":first["manifest_hash"],
            "expected_case_revision":1,"decision":"reviewed","reason":"Human synthetic review"}
        checked=client.post(url+"/review",json=review_payload,headers={"Origin":ORIGIN})
        assert checked.status_code==200,checked.text
        assert checked.json()=={"status":"approved","delivery_authorized":False}
        assert client.post(url+"/review",json=review_payload,headers={"Origin":ORIGIN}).status_code==409
        assert other.post(url+"/review",json=review_payload,headers={"Origin":ORIGIN}).status_code==404
        # Actual A4 adapter path with synthetic metered response (no network).
        with Session(engine) as db:
            name="fixture-report-"+uuid4().hex
            model=db.execute(text("""INSERT INTO model_registry(provider,model_id,revision,stage,capability_key,verification_source,verified_at,enabled)
                VALUES('openai',:n,'1','report',:hash,'synthetic',now(),true) RETURNING id"""),{"n":name,"hash":digest("fixture")}).scalar_one()
            price=db.execute(text("""INSERT INTO ai_price_catalog(model_revision_id,mode,currency,rates,markup_eligible,source,effective_at,verified_at)
                VALUES(:m,'online','USD','{"input_tokens":"0.00001","cached_input_tokens":"0.000001","output_tokens":"0.00002"}',true,'fixture',now(),now()) RETURNING id"""),{"m":model}).scalar_one()
            owner=db.execute(text("SELECT user_id FROM workspace_memberships WHERE workspace_id=:w AND role='owner'"),{"w":w}).scalar_one()
            db.execute(text("""INSERT INTO ai_report_approvals(model_revision_id,price_id,prompt_key,evaluation_artifact_hash,max_input_tokens,max_output_tokens,approved_at,expires_at)
                VALUES(:m,:p,:key,:key,32768,1024,now(),now()+interval '1 day')"""),{"m":model,"p":price,"key":a4_provider.PROMPT_KEY})
            db.execute(text("""INSERT INTO ai_report_transfer_approvals(workspace_id,connection_id,approved_by,prompt_key,approved_at,expires_at)
                VALUES(:w,:c,:u,:key,now(),now()+interval '1 day')"""),{"w":w,"c":c,"u":owner,"key":a4_provider.PROMPT_KEY})
            db.commit()
        settings=settings.model_copy(update={"ai_a4_model_revision":str(model)})
        assert client.get(path).json()["a4_available"] is True
        calls=[]
        def handler(req):
            data=json.loads(json.loads(req.content)["input"][1]["content"]);calls.append(data)
            assert "author_display_name" not in str(data) and "provider_comment_id" not in str(data)
            result={"evidence_ids":[i["id"] for i in data["evidence"]],"citation_ids":[],"focus":["human_review"]}
            return httpx.Response(200,json={"id":"resp_"+uuid4().hex,"model":name,"service_tier":"default","status":"completed",
                "usage":{"input_tokens":100,"input_tokens_details":{"cached_tokens":20},"output_tokens":40,"output_tokens_details":{"reasoning_tokens":0},"total_tokens":140},
                "output":[{"type":"message","role":"assistant","status":"completed","content":[{"type":"output_text","text":json.dumps(result)}]}]})
        paid={**report_request,"request_id":str(uuid4()),"mode":"ai","max_charge_usd":"1"}
        queued=client.post(path,json=paid,headers={"Origin":ORIGIN})
        assert queued.status_code==200,queued.text
        paid_id=UUID(queued.json()["job_id"])
        factory=lambda:httpx.Client(transport=httpx.MockTransport(handler))
        assert a4_reports.process_one(engine,settings,w,paid_id,client_factory=factory,storage_factory=lambda _:store)=="rendering"
        assert a4_reports.process_one(engine,settings,w,paid_id,client_factory=factory,storage_factory=lambda _:store)=="ready"
        assert len(calls)==1
        with Session(engine) as db:
            assert db.execute(text("SELECT total_usd FROM ai_report_cost_events WHERE job_id=:id"),{"id":paid_id}).scalar_one()==Decimal("0.002106")
        versions=client.get(path).json()["versions"]
        assert [v["version_number"] for v in versions]==[2,1]
        assert versions[1]["status"]=="superseded" and versions[0]["status"]=="pending_review"
        assert client.post(url+"/review",json=review_payload,headers={"Origin":ORIGIN}).status_code==409
        assert client.get(url+"/pdf").content==downloaded.content
        revpath=path+"/"+versions[0]["id"]+"/revisions"
        revstart={"request_id":str(uuid4()),"expected_manifest_hash":versions[0]["manifest_hash"],"expected_case_revision":1}
        opened=client.post(revpath,json=revstart,headers={"Origin":ORIGIN});assert opened.status_code==200,opened.text
        thread=revpath+"/"+opened.json()["id"]
        assert other.get(thread).status_code==404
        for n in (1,2):
            msg={"request_id":str(uuid4()),"expected_revision":n,"source":"web","body":f"Synthetic revision feedback {n}"}
            added=client.post(thread+"/messages",json=msg,headers={"Origin":ORIGIN});assert added.status_code==200,added.text
            assert client.post(thread+"/messages",json=msg,headers={"Origin":ORIGIN}).status_code==200
        revision=client.get(thread).json();assert len(revision["messages"])==2
        draft={k:v for k,v in revision["suggested"].items() if k!="needs_manual_condense"}
        proposed=client.post(thread+"/proposal",json={"expected_revision":revision["revision"],"draft":draft},headers={"Origin":ORIGIN});assert proposed.status_code==200,proposed.text
        revision=client.get(thread).json()
        submit={"expected_revision":revision["revision"],"expected_proposal_hash":revision["proposal_hash"]}
        assert client.post(thread+"/submit",json={**submit,"expected_proposal_hash":"0"*64},headers={"Origin":ORIGIN}).status_code==409
        queued=client.post(thread+"/submit",json=submit,headers={"Origin":ORIGIN});assert queued.status_code==200,queued.text
        assert client.post(thread+"/submit",json=submit,headers={"Origin":ORIGIN}).json()==queued.json()
        assert a4_reports.process_one(engine,settings,w,UUID(queued.json()["job_id"]),storage_factory=lambda _:store)=="ready"
        assert [v["version_number"] for v in client.get(path).json()["versions"]]==[3,2,1]
        assert client.get(url+"/pdf").content==downloaded.content
        third=client.get(path).json()["versions"][0];third_path=path+"/"+third["id"]
        approval_payload={"expected_sha256":third["document_sha256"],"expected_manifest_hash":third["manifest_hash"],"expected_case_revision":1,"decision":"reviewed","reason":"Synthetic internal review"}
        assert client.post(third_path+"/review",json=approval_payload,headers={"Origin":ORIGIN}).status_code==200
        packages=third_path+"/packages"
        pack={"request_id":str(uuid4()),"expected_sha256":third["document_sha256"],"expected_manifest_hash":third["manifest_hash"],"expected_case_revision":1,"recipient":"Synthetic manual recipient"}
        prepared=client.post(packages,json=pack,headers={"Origin":ORIGIN});assert prepared.status_code==200,prepared.text
        package=client.get(packages).json()["items"][0];pp=packages+"/"+prepared.json()["id"]
        assert package["manifest"]["channel"]=="manual_export" and package["manifest"]["attachments"]==[]
        appro={"expected_package_hash":package["package_hash"],"password":"safe-test-password-123456","consent":True}
        assert other.post(pp+"/approve",json=appro,headers={"Origin":ORIGIN}).status_code==404
        assert client.post(pp+"/approve",json={**appro,"password":"wrong"},headers={"Origin":ORIGIN}).status_code==403
        assert client.post(pp+"/approve",json={**appro,"expected_package_hash":"0"*64},headers={"Origin":ORIGIN}).status_code==409
        approved=client.post(pp+"/approve",json=appro,headers={"Origin":ORIGIN});assert approved.status_code==200,approved.text
        export={"expected_package_hash":package["package_hash"],"approval_id":approved.json()["approval_id"],"request_id":str(uuid4())}
        assert client.post(pp+"/export",json={**export,"approval_id":str(uuid4())},headers={"Origin":ORIGIN}).status_code==404
        pdf=client.post(pp+"/export",json=export,headers={"Origin":ORIGIN});assert pdf.status_code==200,pdf.text[:200]
        assert sha256(pdf.content).hexdigest()==third["document_sha256"]
        replay=client.post(pp+"/export",json=export,headers={"Origin":ORIGIN});assert replay.headers["X-SafeSphere-Receipt"]==pdf.headers["X-SafeSphere-Receipt"]
        receipt={"expected_package_hash":package["package_hash"],"request_id":str(uuid4()),"event_type":"user_reported_acknowledged"}
        assert client.post(pp+"/receipts",json=receipt,headers={"Origin":ORIGIN}).status_code==409
        assert client.post(pp+"/receipts",json={**receipt,"event_type":"user_reported_submitted"},headers={"Origin":ORIGIN}).json()["externally_verified"] is False
        assert client.post(pp+"/receipts",json={**receipt,"request_id":str(uuid4())},headers={"Origin":ORIGIN}).status_code==200
        revoke={k:v for k,v in export.items() if k!="request_id"}
        assert client.post(pp+"/revoke",json=revoke,headers={"Origin":ORIGIN}).status_code==200
        assert client.post(pp+"/export",json=export,headers={"Origin":ORIGIN}).status_code==409
        # Full trial email route: exact recipient, password approval, explicit
        # consent, scoped PDF bytes and durable no-resend latch. No real email.
        from app import trial_mail
        trial_settings=settings.model_copy(update={"safesphere_profile":"hackathon","smtp_email":"sender@gmail.com",
            "smtp_app_password":"abcdefghijklmnop","cybercrime_email":"trial@gmail.com"})
        monkeypatch.setattr(delivery_api,"get_settings",lambda:trial_settings)
        sent=[]
        def fake_send(s,msg):
            assert msg["To"]=="trial@gmail.com"
            sent.append(next(msg.iter_attachments()).get_payload(decode=True))
        monkeypatch.setattr(trial_mail,"send",fake_send)
        trial_pack={**pack,"request_id":str(uuid4()),"recipient":"trial@gmail.com"}
        trial_prepared=client.post(packages,json=trial_pack,headers={"Origin":ORIGIN})
        assert trial_prepared.status_code==200,trial_prepared.text
        tp=packages+"/"+trial_prepared.json()["id"]
        listing=client.get(packages).json()
        assert listing["trial_email_recipient"]=="trial@gmail.com"
        trial=next(x for x in listing["items"] if x["id"]==trial_prepared.json()["id"])
        payload={"expected_package_hash":trial["package_hash"],"approval_id":str(uuid4()),"expected_recipient":"trial@gmail.com","consent":True}
        assert client.post(tp+"/send-trial-email",json=payload,headers={"Origin":ORIGIN}).status_code==404
        assert not sent
        trial_approval=client.post(tp+"/approve",json={**appro,"expected_package_hash":trial["package_hash"]},headers={"Origin":ORIGIN})
        assert trial_approval.status_code==200,trial_approval.text
        payload["approval_id"]=trial_approval.json()["approval_id"]
        assert client.post(tp+"/send-trial-email",json={**payload,"consent":False},headers={"Origin":ORIGIN}).status_code==422
        assert client.post(tp+"/send-trial-email",json={**payload,"expected_recipient":"other@gmail.com"},headers={"Origin":ORIGIN}).status_code==409
        assert other.post(tp+"/send-trial-email",json=payload,headers={"Origin":ORIGIN}).status_code==404
        assert not sent
        delivered=client.post(tp+"/send-trial-email",json=payload,headers={"Origin":ORIGIN})
        assert delivered.status_code==200,delivered.text
        assert delivered.json()=={"status":"accepted","official_delivery":False}
        assert client.post(tp+"/send-trial-email",json=payload,headers={"Origin":ORIGIN}).json()==delivered.json()
        assert len(sent)==1 and sha256(sent[0]).hexdigest()==third["document_sha256"]
        monkeypatch.setattr(delivery_api,"get_settings",lambda:settings)
        # Duplicate queue delivery is idempotent; source edit invalidates the current evidence.
        comment=UUID(detail["evidence"][0]["comment_id"])
        with Session(engine) as db:
            db.execute(text("""INSERT INTO ai_incident_queue(comment_id,workspace_id,connection_id,post_id)
                SELECT comment_id,workspace_id,connection_id,post_id FROM ai_incident_members WHERE comment_id=:id"""),{"id":comment})
            db.commit()
        assert ai_incidents.process_one(engine,workspace_id=w)
        assert client.get(f"/incidents/{g}").json()["group"]["review_state"]=="confirmed"
        with Session(engine) as db:
            source=db.execute(text("SELECT post_id,provider_comment_id FROM social_comments WHERE id=:id"),{"id":comment}).one()
            persist_page(db,SimpleNamespace(workspace_id=w,connection_id=c,post_id=source.post_id),
                [{"id":source.provider_comment_id,"message":"edited"}],now)
            db.commit()
        assert any(e["status"]=="stale" for e in client.get(f"/incidents/{g}").json()["evidence"])
        assert ai_incidents.process_one(engine,workspace_id=w)
        after=client.get(f"/incidents/{g}").json()["group"]
        assert after["current_count"]==1 and after["review_state"]=="reopened"
        saved=client.get("/evidence-cases/"+case).json()["items"]
        assert any(not i["source_current"] for i in saved)
        assert [i["sha256"] for i in saved]==[i["sha256"] for i in snapshot["items"]]
    finally:
        client.close();other.close()
