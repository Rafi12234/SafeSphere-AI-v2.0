"""Paid-route integration using disposable PostgreSQL and mock HTTP only."""
import os,json
from datetime import datetime,timezone
from decimal import Decimal
from types import SimpleNamespace
from urllib.parse import urlsplit
from uuid import uuid4
import httpx,pytest
from cryptography.fernet import Fernet
from sqlalchemy import text
from sqlalchemy.orm import Session
from app import a1_provider as a1
from app.a1_escalation import route_for_start
from app.a1_worker import process_one_text
from app.ai_results import digest,current_results
from app.comment_versions import persist_page
from app.batch_boundary import insert_batch
from app.config import get_settings
from app.db import get_engine
from app.models import CommentIngestionJob
from test_ingestion_integration import account,fixture_page
from test_a1_provider import response,result

@pytest.mark.skipif(os.getenv("SAFESPHERE_RUN_DB_TESTS")!="1",reason="Disposable PostgreSQL required")
def test_paid_escalation_is_independently_metered_and_reviewed(monkeypatch):
    url=urlsplit(os.environ["DATABASE_URL"])
    assert url.hostname in ("localhost","127.0.0.1") and url.username=="safesphere_ci"
    settings=get_settings().model_copy(update={"ai_a1_enabled":True,"ai_a1_data_transfer_approved":True,
        "ai_openai_api_key":"fixture-microbatch-key","ai_a1_escalation_enabled":True,"facebook_token_encryption_key":Fernet.generate_key().decode()})
    client,w=account();c,p=fixture_page(w,settings);engine=get_engine()
    now=datetime.now(timezone.utc);name="fixture-"+uuid4().hex
    try:
        with Session(engine) as db:
            model=db.execute(text("""INSERT INTO model_registry(provider,model_id,revision,stage,capability_key,verification_source,verified_at,enabled)
                VALUES('openai',:name,'fixture','text',:key,'synthetic only',now(),true) RETURNING id"""),{"name":name,"key":digest("fixture")}).scalar_one()
            price=db.execute(text("""INSERT INTO ai_price_catalog(model_revision_id,mode,currency,rates,markup_eligible,source,effective_at,verified_at)
                VALUES(:m,'online','USD','{"input_tokens":"0.00001","cached_input_tokens":"0.000001","output_tokens":"0.00002"}',true,'synthetic only',now(),now()) RETURNING id"""),{"m":model}).scalar_one()
            members=persist_page(db,SimpleNamespace(workspace_id=w,connection_id=c,post_id=p),
                [{"id":"micro-"+str(i),"message":"Comment "+str(i)} for i in range(3)],now).members
            job=CommentIngestionJob(workspace_id=w,connection_id=c,post_id=p,execution_kind="analysis",sync_mode="history",status="awaiting_analysis",pages_fetched=1)
            db.add(job);db.flush();j=job.id
            keys={"w":w,"c":c,"p":p,"j":j,"m":model,"price":price,"key":digest("fixture"),
                "prompt":a1.PROMPT_KEY,"policy":a1.POLICY_KEY,"extractor":a1.EXTRACTOR_KEY,"batch_prompt":a1.BATCH_PROMPT_KEY}
            db.execute(text("INSERT INTO ai_workspace_budgets(workspace_id,cap_usd,approved_at) VALUES(:w,10,now())"),keys)
            db.execute(text("""INSERT INTO analysis_runs(job_id,workspace_id,connection_id,post_id,profile,configuration_key,status,budget_approved)
                VALUES(:j,:w,:c,:p,'real',:key,'active',true)"""),keys)
            db.execute(text("""INSERT INTO analysis_run_models(job_id,stage,model_revision_id,prompt_key,policy_key,extractor_key)
                VALUES(:j,'text',:m,:prompt,:policy,:extractor)"""),keys)
            db.execute(text("""INSERT INTO ai_run_budgets(job_id,workspace_id,connection_id,post_id,cap_usd,approved_at)
                VALUES(:j,:w,:c,:p,10,now())"""),keys)
            approved=db.execute(text("""INSERT INTO ai_a1_model_approvals(model_revision_id,price_id,prompt_key,policy_key,extractor_key,
                evaluation_artifact_hash,max_input_tokens,max_output_tokens,approved_at,expires_at)
                VALUES(:m,:price,:prompt,:policy,:extractor,:key,32768,1024,now(),now()+interval '1 hour') RETURNING id"""),keys).scalar_one()
            owner=db.execute(text("SELECT user_id FROM workspace_memberships WHERE workspace_id=:w AND role='owner'"),keys).scalar_one()
            db.execute(text("""INSERT INTO ai_text_transfer_approvals(workspace_id,connection_id,provider,policy_key,approved_by,approved_at,expires_at)
                VALUES(:w,:c,'openai',:policy,:owner,now(),now()+interval '1 hour')"""),{**keys,"owner":owner})
            stronger_name="stronger-"+uuid4().hex
            stronger=db.execute(text("""INSERT INTO model_registry(provider,model_id,revision,stage,capability_key,verification_source,verified_at,enabled)
                VALUES('openai',:name,'fixture','text',:key,'synthetic only',now(),true) RETURNING id"""),{"name":stronger_name,"key":digest("stronger fixture")}).scalar_one()
            stronger_price=db.execute(text("""INSERT INTO ai_price_catalog(model_revision_id,mode,currency,rates,markup_eligible,source,effective_at,verified_at)
                VALUES(:m,'online','USD','{"input_tokens":"0.00002","cached_input_tokens":"0.000002","output_tokens":"0.00004"}',true,'synthetic only',now(),now()) RETURNING id"""),{"m":stronger}).scalar_one()
            second=db.execute(text("""INSERT INTO ai_a1_model_approvals(model_revision_id,price_id,prompt_key,policy_key,extractor_key,
                evaluation_artifact_hash,max_input_tokens,max_output_tokens,approved_at,expires_at)
                VALUES(:m,:price,:prompt,:policy,:extractor,:key,32768,1024,now(),now()+interval '1 hour') RETURNING id"""),
                {**keys,"m":stronger,"price":stronger_price}).scalar_one()
            route=db.execute(text("""INSERT INTO ai_a1_escalation_approvals(primary_approval_id,stronger_approval_id,evaluation_artifact_hash,
                approved_at,expires_at) VALUES(:primary,:stronger,:key,now(),now()+interval '1 hour') RETURNING id"""),
                {**keys,"primary":approved,"stronger":second}).scalar_one()
            assert route_for_start(db,w,c,model)==route
            db.execute(text("INSERT INTO analysis_run_text_escalation(job_id,approval_id) VALUES(:j,:a)"),{**keys,"a":route})
            insert_batch(db,job,members,now,lane="history",page_number=1)
            db.commit()
        calls=[];primary_count=0
        def handler(request):
            nonlocal primary_count
            body=json.loads(request.content);data=json.loads(body["input"][1]["content"])
            ident=SimpleNamespace(comment_id=data["comment_id"],content_version=data["content_version"])
            current=body["model"];calls.append(current)
            raw=response(ident,current)
            if current==name:
                primary_count+=1
                value=result(ident)
                if primary_count!=2:
                    value.update(primary_label="uncertain",labels=["uncertain"],severity="low",uncertainty="high",requires_review=True)
            else:
                assert current==stronger_name
                value=result(ident)
                value.update(primary_label="threat",labels=["threat"],severity="high",requires_review=True,
                    speech_context="direct_abuse",target_type="individual",
                    evidence_spans=[{"start":0,"end":len(data["text"]),"quote":data["text"]}])
            raw["output"][-1]["content"][0]["text"]=json.dumps(value)
            return httpx.Response(200,json=raw)
        factory=lambda:httpx.Client(transport=httpx.MockTransport(handler))
        assert process_one_text(engine,settings,w,j,client_factory=factory)=="completed"
        assert process_one_text(engine,settings,w,j,client_factory=factory)=="completed"
        assert process_one_text(engine,settings.model_copy(update={"ai_a1_escalation_enabled":False}),w,j,client_factory=factory)=="completed"
        assert calls==[name,stronger_name,name,name]
        with Session(engine) as db:
            assert db.get(CommentIngestionJob,j).status=="failed" # disabled needed escalation is partial
            assert db.execute(text("SELECT spent_usd FROM ai_run_budgets WHERE job_id=:j"),keys).scalar_one()==Decimal("0.010530")
            rows=db.execute(text("""SELECT a.payload,a.outcome FROM ai_stage_results a WHERE a.workspace_id=:w
                ORDER BY a.created_at"""),keys).all()
            assert len(rows)==3
            escalated=next(x for x in rows if x.payload.get("escalation",{}).get("status")=="completed")
            assert escalated.payload["primary_label"]=="threat"
            assert escalated.payload["escalation"]["primary"]["primary_label"]=="uncertain"
            assert escalated.payload["escalation"]["stronger"]["primary_label"]=="threat"
            disabled=next(x for x in rows if x.payload.get("escalation",{}).get("status")=="disabled")
            assert disabled.outcome=="partial" and disabled.payload["requires_review"]
            receipt=db.execute(text("""SELECT r.primary_event_id,r.stronger_event_id FROM ai_text_escalation_receipts r
                JOIN ai_stage_results a ON a.id=r.result_id WHERE a.workspace_id=:w"""),keys).one()
            assert receipt.primary_event_id!=receipt.stronger_event_id
            assert db.execute(text("""SELECT count(*) FROM ai_cost_reservations WHERE job_id=:j AND call_key='escalation'
                AND status='settled'"""),keys).scalar_one()==1
    finally:
        client.close()
