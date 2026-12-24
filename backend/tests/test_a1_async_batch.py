"""Disposable PostgreSQL and mock provider; no paid requests."""
import json,os,re
from datetime import datetime,timezone
from decimal import Decimal
from types import SimpleNamespace
from urllib.parse import urlsplit
from uuid import uuid4
import httpx,pytest
from cryptography.fernet import Fernet
from sqlalchemy import text
from sqlalchemy.orm import Session
from app import a1_provider as a1,a1_async_batch as batch
from app.a1_worker import process_one_text
from app.ai_results import digest,current_results
from app.comment_versions import persist_page
from app.batch_boundary import insert_batch
from app.config import get_settings
from app.db import get_engine
from app.models import CommentIngestionJob,SocialConnection
from test_ingestion_integration import account,fixture_page
from test_a1_provider import response,result
@pytest.mark.skipif(os.getenv("SAFESPHERE_RUN_DB_TESTS")!="1",reason="Disposable PostgreSQL required")
def test_async_batch_resume_usage_expiry_cleanup(monkeypatch):
    url=urlsplit(os.environ["DATABASE_URL"])
    assert url.hostname in ("localhost","127.0.0.1") and url.username=="safesphere_ci"
    settings=get_settings().model_copy(update={"ai_a1_enabled":True,"ai_a1_data_transfer_approved":True,
        "ai_openai_api_key":"fixture-microbatch-key","ai_a1_async_batch_size":3,"ai_a1_async_batch_transfer_approved":True,"facebook_token_encryption_key":Fernet.generate_key().decode()})
    client,w=account();c,p=fixture_page(w,settings);engine=get_engine()
    now=datetime.now(timezone.utc);name="fixture-"+uuid4().hex
    try:
        with Session(engine) as db:
            db.get(SocialConnection,c).retention_days=7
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
            transfer=db.execute(text("""INSERT INTO ai_text_transfer_approvals(workspace_id,connection_id,provider,policy_key,approved_by,approved_at,expires_at)
                VALUES(:w,:c,'openai',:policy,:owner,now(),now()+interval '1 hour') RETURNING id"""),{**keys,"owner":owner}).scalar_one()
            batch_price=db.execute(text("""INSERT INTO ai_price_catalog(model_revision_id,mode,currency,rates,markup_eligible,source,effective_at,verified_at)
                VALUES(:m,'batch','USD','{"input_tokens":"0.000005","cached_input_tokens":"0.0000005","output_tokens":"0.00001"}',true,'synthetic batch rate',now(),now()) RETURNING id"""),keys).scalar_one()
            db.execute(text("""INSERT INTO ai_a1_async_batch_approvals(approval_id,price_id,transfer_id,evaluation_artifact_hash,max_items,approved_at,expires_at)
                VALUES(:a,:price,:transfer,:key,3,now(),now()+interval '1 hour')"""),{**keys,"a":approved,"price":batch_price,"transfer":transfer})
            insert_batch(db,job,members,now,lane="history",page_number=1)
            db.commit()
        calls=[];submitted=[];remote={};terminal=False
        def handler(request):
            calls.append((request.method,request.url.path))
            if request.method=="POST" and request.url.path=="/v1/files":
                rows=re.findall(rb'\{"custom_id":.*\}',request.content)
                submitted.extend(json.loads(r) for r in rows)
                assert len(submitted)==3
                size=sum(len(r)+1 for r in rows)
                return httpx.Response(200,json={"id":"file-fixture","purpose":"batch","bytes":size})
            if request.method=="POST" and request.url.path=="/v1/batches":
                data=json.loads(request.content)
                remote.update(id="batch_fixture",input_file_id=data["input_file_id"],endpoint=data["endpoint"],
                    metadata=data["metadata"],status="in_progress",output_file_id=None,error_file_id=None)
                return httpx.Response(200,json=remote)
            if request.method=="GET" and request.url.path=="/v1/batches/batch_fixture":
                if terminal:
                    remote.update(status="expired",output_file_id="file-result",error_file_id="file-errors")
                return httpx.Response(200,json=remote)
            if request.url.path=="/v1/files/file-result/content":
                rows=[]
                for item in submitted[:2]:
                    info=json.loads(item["body"]["input"][1]["content"])
                    ident=SimpleNamespace(comment_id=info["comment_id"],content_version=info["content_version"])
                    rows.append({"custom_id":item["custom_id"],"response":{"status_code":200,"body":response(ident,name)},"error":None})
                return httpx.Response(200,content="\n".join(json.dumps(r) for r in rows))
            if request.url.path=="/v1/files/file-errors/content":
                return httpx.Response(200,json={"custom_id":submitted[2]["custom_id"],"response":None,"error":{"code":"batch_expired"}})
            if request.method=="DELETE":
                return httpx.Response(200,json={"id":request.url.path.split("/")[-1],"deleted":True})
            # The single retried item is processed at the normal online rate.
            if request.method=="POST" and request.url.path=="/v1/responses":
                data=json.loads(json.loads(request.content)["input"][1]["content"])
                return httpx.Response(200,json=response(SimpleNamespace(comment_id=data["comment_id"],content_version=data["content_version"]),name))
            raise AssertionError("Unexpected HTTP call")
        factory=lambda:httpx.Client(transport=httpx.MockTransport(handler))
        assert process_one_text(engine,settings,w,j,client_factory=factory)=="submitted"
        assert calls==[("POST","/v1/files"),("POST","/v1/batches")]
        assert process_one_text(engine,settings,w,j,client_factory=factory)=="idle"
        with Session(engine) as db:
            g=db.execute(text("SELECT * FROM ai_async_batches WHERE job_id=:j"),keys).mappings().one()
            assert g["status"]=="submitted" and g["provider_batch_id"]=="batch_fixture"
            assert db.get(CommentIngestionJob,j).status=="awaiting_analysis"
            db.execute(text("UPDATE ai_async_batches SET next_poll_at=now() WHERE id=:g"),{"g":g["id"]})
            db.commit()
        assert batch.poll_one(engine,settings,uuid4(),j,client_factory=factory)=="idle"
        assert batch.poll_one(engine,settings,w,j,client_factory=factory)=="waiting"
        terminal=True
        with Session(engine) as db:
            db.execute(text("UPDATE ai_async_batches SET next_poll_at=now() WHERE id=:g"),{"g":g["id"]})
            # Simulate restart after original task leases expired.
            db.execute(text("UPDATE processing_tasks SET lease_until=now()-interval '1 second' WHERE batch_id=:b"),{"b":g["batch_id"]})
            db.commit()
        assert batch.poll_one(engine,settings,w,j,client_factory=factory)=="completed"
        assert batch.poll_one(engine,settings,w,j,client_factory=factory)=="done"
        with Session(engine) as db:
            assert db.execute(text("SELECT status FROM ai_async_batches WHERE id=:g"),{"g":g["id"]}).scalar_one()=="done"
            assert db.execute(text("SELECT count(*) FROM ai_async_batch_items WHERE group_id=:g AND status='completed'"),{"g":g["id"]}).scalar_one()==2
            assert db.execute(text("SELECT count(*) FROM ai_async_batch_items WHERE group_id=:g AND status='retry'"),{"g":g["id"]}).scalar_one()==1
            assert db.execute(text("SELECT spent_usd FROM ai_run_budgets WHERE job_id=:j"),keys).scalar_one()==Decimal("0.002106")
            assert db.get(CommentIngestionJob,j).status=="awaiting_analysis"
            db.execute(text("UPDATE processing_tasks SET available_at=now() WHERE batch_id=:b AND status='retry'"),{"b":g["batch_id"]})
            db.commit()
        assert process_one_text(engine,settings,w,j,client_factory=factory)=="completed"
        with Session(engine) as db:
            assert db.get(CommentIngestionJob,j).status=="completed"
            assert db.execute(text("SELECT count(*) FROM analysis_run_current WHERE job_id=:j AND outcome='analyzed'"),keys).scalar_one()==3
            assert db.execute(text("SELECT spent_usd FROM ai_run_budgets WHERE job_id=:j"),keys).scalar_one()==Decimal("0.004212")
        assert calls.count(("POST","/v1/batches"))==1
        assert sum(method=="DELETE" for method,_ in calls)==3
    finally:
        client.close()
