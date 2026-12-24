"""Same-history-scope shared response, actual metering and per-item validation."""
import json,os
from datetime import datetime,timezone
from decimal import Decimal
from types import SimpleNamespace
from urllib.parse import urlsplit
from uuid import uuid4
import httpx,pytest
from cryptography.fernet import Fernet
from sqlalchemy import text
from sqlalchemy.orm import Session
from app import a1_provider as a1,a1_microbatch as mb
from app.a1_worker import process_one_text
from app.ai_results import digest,current_results
from app.ai_text import build_input
from app.comment_versions import persist_page
from app.batch_boundary import insert_batch
from app.config import get_settings
from app.db import get_engine
from app.models import CommentIngestionJob
from test_ingestion_integration import account,fixture_page
from test_a1_provider import response,result

def test_shared_units_and_independent_results():
    units={"input_tokens":101,"cached_input_tokens":11,"output_tokens":40}
    shares=mb.allocate(units,3)
    assert {k:sum(x[k] for x in shares) for k in units}==units
    items=[(SimpleNamespace(comment_id=uuid4(),content_version=1),build_input("hello","caption")) for _ in range(3)]
    approve=a1.ApprovedConfig("fixture",uuid4(),32768,1024,uuid4(),uuid4())
    body=mb.body_for(items,approve,mb.BatchApproval(uuid4(),3,32768,4096))
    assert len(json.loads(body["input"][1]["content"])["items"])==3
    raw=response(items[0][0],"fixture")
    raw["output"][-1]["content"][0]["text"]=json.dumps({"items":[result(items[0][0]),result(items[1][0]),result(items[1][0])]})
    outputs=mb.outputs_for(raw,items)
    assert set(outputs)=={str(items[0][0].comment_id)}
    with pytest.raises(ValueError):
        mb.body_for([items[0],(items[1][0],build_input("hi","different"))],approve,mb.BatchApproval(uuid4(),3,32768,4096))

@pytest.mark.skipif(os.getenv("SAFESPHERE_RUN_DB_TESTS")!="1",reason="Disposable PostgreSQL required")
def test_microbatch_actual_shared_receipt_and_missing_item(monkeypatch):
    url=urlsplit(os.environ["DATABASE_URL"])
    assert url.hostname in ("localhost","127.0.0.1") and url.username=="safesphere_ci"
    settings=get_settings().model_copy(update={"ai_a1_enabled":True,"ai_a1_data_transfer_approved":True,
        "ai_openai_api_key":"fixture-microbatch-key","ai_a1_microbatch_size":3,"facebook_token_encryption_key":Fernet.generate_key().decode()})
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
            db.execute(text("""INSERT INTO ai_a1_microbatch_approvals(approval_id,batch_prompt_key,evaluation_artifact_hash,max_items,
                max_input_tokens,max_output_tokens,approved_at,expires_at)
                VALUES(:approved,:batch_prompt,:key,3,32768,4096,now(),now()+interval '1 hour')"""),{**keys,"approved":approved})
            owner=db.execute(text("SELECT user_id FROM workspace_memberships WHERE workspace_id=:w AND role='owner'"),keys).scalar_one()
            db.execute(text("""INSERT INTO ai_text_transfer_approvals(workspace_id,connection_id,provider,policy_key,approved_by,approved_at,expires_at)
                VALUES(:w,:c,'openai',:policy,:owner,now(),now()+interval '1 hour')"""),{**keys,"owner":owner})
            insert_batch(db,job,members,now,lane="history",page_number=1)
            db.commit()
        calls=[]
        def transport(request):
            body=json.loads(request.content)
            items=json.loads(body["input"][1]["content"])["items"]
            calls.append(items)
            identities=[SimpleNamespace(comment_id=i["comment_id"],content_version=i["content_version"]) for i in items]
            raw=response(identities[0],name)
            raw["output"][-1]["content"][0]["text"]=json.dumps({"items":[result(i) for i in identities[:2]]})
            return httpx.Response(200,json=raw)
        factory=lambda:httpx.Client(transport=httpx.MockTransport(transport))
        assert process_one_text(engine,settings,w,j,client_factory=factory)=="completed"
        assert len(calls)==1 and len(calls[0])==3
        assert process_one_text(engine,settings,w,j,client_factory=factory)=="idle"
        with Session(engine) as db:
            shared=db.execute(text("SELECT * FROM ai_microbatch_calls WHERE job_id=:j"),keys).mappings().one()
            assert shared["status"]=="settled" and shared["actual_units"]=={"input_tokens":"80","cached_input_tokens":"20","output_tokens":"40"}
            events=db.execute(text("SELECT units,total_usd FROM ai_cost_events WHERE shared_call_id=:g"),{"g":shared["id"]}).all()
            assert len(events)==3 and sum(x.total_usd for x in events)==Decimal("0.002106")
            assert {k:sum(int(x.units[k]) for x in events) for k in shared["actual_units"]}=={"input_tokens":80,"cached_input_tokens":20,"output_tokens":40}
            assert db.get(CommentIngestionJob,j).status=="failed"
            assert db.execute(text("SELECT count(*) FROM analysis_run_current WHERE job_id=:j AND outcome='analyzed'"),keys).scalar_one()==2
            assert db.execute(text("SELECT count(*) FROM analysis_run_current WHERE job_id=:j AND outcome='failed'"),keys).scalar_one()==1
        assert len(mb.settle_shared(engine,w,shared["id"],shared["provider_request_id"],{"input_tokens":80,"cached_input_tokens":20,"output_tokens":40}))==3
    finally:
        client.close()
