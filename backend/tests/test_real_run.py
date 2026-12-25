"""Approved real-profile orchestration with disposable DB and mock providers."""
import json,os
from datetime import datetime,timezone,timedelta
from types import SimpleNamespace
from urllib.parse import urlsplit
from uuid import uuid4
import httpx,pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from cryptography.fernet import Fernet
from app import real_run,a1_provider,a2_provider,ingestion_worker
from app.ai_results import digest,current_results
from app.comment_versions import persist_page
from app.config import get_settings
from app.db import get_engine
from app.models import CommentIngestionJob,SocialConnection
from test_ingestion_integration import account,fixture_page
from test_a1_provider import response,result

@pytest.mark.skipif(os.getenv("SAFESPHERE_RUN_DB_TESTS")!="1",reason="Disposable PostgreSQL required")
@pytest.mark.parametrize("provider",["openai","ollama_local"])
def test_approved_run_history_and_fresh_lanes(monkeypatch,provider):
    local=provider=="ollama_local"
    revision="a"*64 if local else "fixture"
    rates={"input_tokens":"0","cached_input_tokens":"0","output_tokens":"0"} if local else {"input_tokens":"0.00001","cached_input_tokens":"0.000001","output_tokens":"0.00002"}
    url=urlsplit(os.environ["DATABASE_URL"])
    assert url.hostname in ("localhost","127.0.0.1") and url.username=="safesphere_ci"
    settings=get_settings().model_copy(update={"ai_real_runs_enabled":True,"comment_ingestion_enabled":True,
        "meta_gateway_enabled":True,"outbox_dispatch_enabled":True,"meta_webhook_enabled":True,
        "ai_a1_enabled":True,"ai_a1_data_transfer_approved":True,"ai_a2_enabled":True,
        "ai_a2_data_transfer_approved":True,"ai_a2_decoder_isolation_approved":True,
        "ai_real_provider":provider,"ai_local_inference_enabled":local,"ai_local_inference_isolated":local,
        "ai_openai_api_key":"" if local else "fixture-real-run-key","media_storage_enabled":True,
        "media_s3_bucket":"fixture-media","media_s3_access_key":"fixture","media_s3_secret_key":"fixture",
        "facebook_token_encryption_key":Fernet.generate_key().decode()})
    client,w=account();outsider,ow=account()
    c,p=fixture_page(w,settings);engine=get_engine()
    try:
        with Session(engine) as db:
            owner=db.execute(text("SELECT user_id FROM workspace_memberships WHERE workspace_id=:w AND role='owner'"),{"w":w}).scalar_one()
            wrong=db.execute(text("SELECT user_id FROM workspace_memberships WHERE workspace_id=:w AND role='owner'"),{"w":ow}).scalar_one()
            db.get(SocialConnection,c).retention_days=7
            db.execute(text("INSERT INTO ai_workspace_budgets(workspace_id,cap_usd,approved_at) VALUES(:w,10,now())"),{"w":w})
            models={};names={}
            for stage in real_run.STAGES:
                adapter=a1_provider if stage=="text" else a2_provider
                names[stage]="fixture-"+stage+"-"+uuid4().hex+(":local" if local else "")
                m=db.execute(text("""INSERT INTO model_registry(provider,model_id,revision,stage,capability_key,
                    verification_source,verified_at,enabled) VALUES(:provider,:name,:revision,:stage,:key,'CI fixture only',now(),true)
                    RETURNING id"""),{"name":names[stage],"stage":stage,"key":digest("fixture-"+stage),"provider":provider,"revision":revision}).scalar_one()
                models[stage]=m
                price=db.execute(text("""INSERT INTO ai_price_catalog(model_revision_id,mode,currency,rates,markup_eligible,
                    source,effective_at,verified_at) VALUES(:m,:mode,'USD',CAST(:rates AS jsonb),:markup,
                    'CI fixture only',now(),now()) RETURNING id"""),{"m":m,"mode":"internal" if local else "online","rates":json.dumps(rates),"markup":not local}).scalar_one()
                values={"m":m,"price":price,"prompt":adapter.PROMPT_KEY,"policy":adapter.POLICY_KEY,
                    "extractor":adapter.EXTRACTOR_KEY,"artifact":digest("fixture")}
                if stage=="text":
                    db.execute(text("""INSERT INTO ai_a1_model_approvals(model_revision_id,price_id,prompt_key,policy_key,extractor_key,
                        evaluation_artifact_hash,max_input_tokens,max_output_tokens,approved_at,expires_at)
                        VALUES(:m,:price,:prompt,:policy,:extractor,:artifact,32768,1024,now(),now()+interval '1 hour')"""),values)
                else:
                    db.execute(text("""INSERT INTO ai_a2_model_approvals(model_revision_id,price_id,prompt_key,policy_key,extractor_key,
                        evaluation_artifact_hash,max_input_tokens,max_output_tokens,max_image_tokens_per_frame,approved_at,expires_at)
                        VALUES(:m,:price,:prompt,:policy,:extractor,:artifact,32768,1024,2048,now(),now()+interval '1 hour')"""),values)
            db.commit()
        def start(**changes):
            args={"models":models,"cap_usd":"5","monitor":True,**changes}
            return real_run.start_run(engine,settings,w,p,owner,**args)
        with pytest.raises(ValueError):
            start()
        with Session(engine) as db:
            params={"w":w,"c":c,"p":p,"owner":owner,"policy":a1_provider.POLICY_KEY,"provider":provider}
            db.execute(text("""INSERT INTO ai_text_transfer_approvals(workspace_id,connection_id,provider,policy_key,
                approved_by,approved_at,expires_at) VALUES(:w,:c,:provider,:policy,:owner,now(),now()+interval '1 hour')"""),params)
            db.execute(text("""INSERT INTO ai_media_transfer_approvals(workspace_id,connection_id,provider,policy_key,
                approved_by,approved_at,expires_at) VALUES(:w,:c,:provider,:policy,:owner,now(),now()+interval '1 hour')"""),
                {**params,"policy":a2_provider.POLICY_KEY})
            db.execute(text("""INSERT INTO post_webhook_subscriptions(post_id,workspace_id,connection_id,enabled)
                VALUES(:p,:w,:c,true)"""),params)
            db.commit()
        with pytest.raises(ValueError,match="owner"):
            real_run.start_run(engine,settings,w,p,wrong,models=models,cap_usd="5")
        with pytest.raises(ValueError,match="cap"):
            start(cap_usd="11")
        with pytest.raises(ValueError,match="disabled"):
            real_run.start_run(engine,settings.model_copy(update={"ai_local_inference_enabled":False} if local else {"ai_openai_api_key":""}),w,p,owner,models=models,cap_usd="5")
        from app import analysis_api
        from test_ingestion_integration import ORIGIN
        settings=settings.model_copy(update={"ai_public_launch_enabled":True,"ai_real_scheduler_enabled":True,
            **{"ai_default_"+stage+"_model_revision":str(model) for stage,model in models.items()}})
        monkeypatch.setattr(analysis_api,"get_settings",lambda:settings)
        assert client.get(f"/analysis/posts/{p}/readiness").json()["ready"]
        assert outsider.get(f"/analysis/posts/{p}/readiness").status_code==404
        response_start=client.post(f"/analysis/posts/{p}/start",json={"cap_usd":"5","monitor":True},headers={"Origin":ORIGIN})
        assert response_start.status_code==202,response_start.text
        from uuid import UUID
        j=UUID(response_start.json()["job_id"])
        assert start()==j
        assert outsider.get(f"/analysis/runs/{j}").status_code==404
        assert client.get(f"/analysis/runs/{j}").json()["budget"]["cap_usd"]=="5"
        paused=client.post(f"/analysis/runs/{j}/control",json={"action":"pause"},headers={"Origin":ORIGIN})
        assert paused.status_code==200 and paused.json()["status"]=="paused"
        assert real_run.process_one(engine,settings,w,j,"history")=="blocked"
        resumed=client.post(f"/analysis/runs/{j}/control",json={"action":"resume"},headers={"Origin":ORIGIN})
        assert resumed.status_code==200 and resumed.json()["status"]=="active"
        with pytest.raises(ValueError,match="incompatible"):
            start(cap_usd="4")
        calls=[]
        def fetch(*args,**kwargs):
            cursor=args[4];calls.append(cursor)
            if cursor is None:
                return {"comments":[{"id":"hist-one","message":"first"}],"next_cursor":"next"}
            assert cursor=="next"
            return {"comments":[{"id":"hist-two","message":"second"}],"next_cursor":None}
        monkeypatch.setattr(ingestion_worker,"fetch_comment_batch",fetch)
        def transport(request):
            if local:
                assert request.url.host=="127.0.0.1"
                if request.url.path.endswith("/tags"):
                    return httpx.Response(200,json={"models":[{"name":name,"model":name,"digest":revision} for name in names.values()]})
                assert request.url.path.endswith("/chat")
                body=json.loads(request.content);data=json.loads(body["messages"][1]["content"])
                assert body["model"]==names["text"]
                identity=SimpleNamespace(comment_id=data["comment_id"],content_version=data["content_version"])
                return httpx.Response(200,json={"model":names["text"],"done":True,"done_reason":"stop","prompt_eval_count":100,"eval_count":20,
                    "message":{"role":"assistant","content":json.dumps(result(identity))}})
            body=json.loads(request.content)
            data=json.loads(body["input"][1]["content"])
            identity=SimpleNamespace(comment_id=data["comment_id"],content_version=data["content_version"])
            assert body["model"]==names["text"]
            return httpx.Response(200,json=response(identity,names["text"]))
        factory=lambda:httpx.Client(transport=httpx.MockTransport(transport))
        assert not ingestion_worker.process_one_page(engine,settings,allow_analysis=True,workspace_id=w,job_id=j)
        assert real_run.process_one(engine,settings,ow,j,"history")=="blocked"
        assert real_run.process_one(engine,settings,w,j,"history")=="fetched"
        assert calls==[None]
        assert real_run.process_one(engine,settings,w,j,"history")=="idle"
        # A newly hydrated event is independently owned by a fresh batch.
        with Session(engine) as db:
            persist_page(db,SimpleNamespace(workspace_id=w,connection_id=c,post_id=p),
                [{"id":"fresh-one","message":"fresh"}],datetime.now(timezone.utc))
            db.commit()
        assert real_run.process_one(engine,settings,w,j,"fresh")=="routed"
        with Session(engine) as db:
            assert db.execute(text("SELECT count(*) FROM analysis_batches WHERE job_id=:j AND status='open'"),{"j":j}).scalar_one()==2
        assert real_run.process_one(engine,settings,w,j,"history")=="idle"
        assert real_run.process_one(engine,settings,w,j,"text",client_factory=factory)=="completed"
        assert real_run.process_one(engine,settings,w,j,"text",client_factory=factory)=="completed"
        with Session(engine) as db:
            job=db.get(CommentIngestionJob,j)
            assert job.status=="pending" and job.pages_fetched==1
            job.available_at=datetime.now(timezone.utc)-timedelta(seconds=1)
            db.commit()
        assert real_run.process_one(engine,settings,w,j,"history")=="fetched"
        assert calls==[None,"next"]
        assert real_run.process_one(engine,settings,w,j,"text",client_factory=factory)=="completed"
        with Session(engine) as db:
            job=db.get(CommentIngestionJob,j)
            assert job.status=="completed" and job.pages_fetched==2
            assert db.execute(text("SELECT status FROM analysis_runs WHERE job_id=:j"),{"j":j}).scalar_one()=="active"
            assert db.execute(text("SELECT count(*) FROM analysis_run_current WHERE job_id=:j AND outcome='analyzed'"),{"j":j}).scalar_one()==3
            assert db.execute(text("""SELECT count(*) FROM ai_cost_events e JOIN ai_cost_reservations r ON r.id=e.reservation_id
                WHERE r.job_id=:j"""),{"j":j}).scalar_one()==3
            receipt=db.execute(text("""SELECT count(*) FILTER(WHERE e.provider=:provider) AS provider_count,
                count(*) FILTER(WHERE e.total_usd=0) AS zero_count FROM ai_cost_events e
                JOIN ai_cost_reservations r ON r.id=e.reservation_id WHERE r.job_id=:j"""),{"j":j,"provider":provider}).mappings().one()
            assert receipt["provider_count"]==3
            assert receipt["zero_count"]==(3 if local else 0)
            db.execute(text("UPDATE ai_text_transfer_approvals SET revoked_at=now() WHERE workspace_id=:w"),{"w":w})
            db.commit()
        assert real_run.process_one(engine,settings,w,j,"fresh")=="blocked"
        with Session(engine) as db:
            ident=db.execute(text("SELECT comment_id FROM analysis_run_current WHERE job_id=:j LIMIT 1"),{"j":j}).scalar_one()
        assert client.get(f"/analysis/runs/{j}/comments/{ident}").json()["results"]
        assert outsider.get(f"/analysis/runs/{j}/comments/{ident}").status_code==404
        stopped=client.post(f"/analysis/runs/{j}/control",json={"action":"stop"},headers={"Origin":ORIGIN})
        assert stopped.status_code==200 and stopped.json()["status"]=="stopped"
        assert real_run.process_one(engine,settings,w,j,"history")=="blocked"
        from app.real_scheduler import run_page,process_round
        assert all(run!=j for _,run in run_page(engine))
        assert process_round(engine,settings.model_copy(update={"ai_real_scheduler_enabled":False}),"text")== (None,{"disabled":1})
    finally:
        client.close();outsider.close()


@pytest.mark.skipif(os.getenv("SAFESPHERE_RUN_DB_TESTS")!="1",reason="Disposable PostgreSQL required")
def test_free_trial_uses_saved_real_versions_not_meta_or_samples(monkeypatch):
    from app import analysis_api,gemini_free_provider
    from test_ingestion_integration import ORIGIN
    from uuid import UUID
    url=urlsplit(os.environ["DATABASE_URL"])
    assert url.hostname in ("localhost","127.0.0.1") and url.username=="safesphere_ci"
    s=get_settings().model_copy(update={"safesphere_profile":"hackathon","ai_real_provider":"gemini_free",
        "gemini_free_real_content_enabled":True,"gemini_demo_enabled":False,"gemini_api_key":"A"*32+","+"B"*32,
        "gemini_project_ids":"project-one,project-two",
        "gemini_model":"gemini-test","gemini_expected_model_version":"gemini-test-001",
        "ai_real_runs_enabled":True,"ai_real_scheduler_enabled":True,"ai_public_launch_enabled":True,
        "comment_ingestion_enabled":True,"meta_gateway_enabled":True,"outbox_dispatch_enabled":True,
        "ai_a1_enabled":True,"ai_a1_data_transfer_approved":True,"ai_a2_enabled":True,"ai_a2_data_transfer_approved":True,
        "ai_a2_decoder_isolation_approved":True,"media_storage_enabled":True,"media_storage_provider":"s3",
        "media_s3_bucket":"fixture-media","media_s3_access_key":"fixture","media_s3_secret_key":"fixture",
        "facebook_token_encryption_key":Fernet.generate_key().decode()})
    assert gemini_free_provider.enabled(s) and real_run.configured(s)
    monkeypatch.setattr(analysis_api,"get_settings",lambda:s)
    client,w=account();outsider,ow=account()
    c,p=fixture_page(w,s);engine=get_engine()
    try:
        with Session(engine) as db:
            db.get(SocialConnection,c).retention_days=7
            scope=SimpleNamespace(workspace_id=w,connection_id=c,post_id=p)
            persist_page(db,scope,[{"id":"stored-comment","message":"Rude words","author_name":"Fixture Author"},
                {"id":"withheld-comment","message":"Contact user@example.com","author_name":"Another Author"}],datetime.now(timezone.utc))
            db.commit()
        endpoint=f"/analysis/posts/{p}/start";headers={"Origin":ORIGIN}
        assert client.get(f"/analysis/posts/{p}/readiness").json()["free_trial"]
        assert client.post(endpoint,json={"cap_usd":"0"},headers=headers).status_code==409
        payload={"cap_usd":"0","free_content_confirmed":True}
        assert outsider.post(endpoint,json=payload,headers=headers).status_code==404
        started=client.post(endpoint,json=payload,headers=headers)
        assert started.status_code==202,started.text
        j=UUID(started.json()["job_id"])
        with Session(engine) as db:
            persist_page(db,scope,[{"id":"new-unreviewed","message":"Unreviewed comment"}],datetime.now(timezone.utc));db.commit()
        def no_fetch(*args,**kwargs):raise AssertionError("Unexpected Meta refetch")
        monkeypatch.setattr(ingestion_worker,"fetch_comment_batch",no_fetch)
        assert real_run.process_one(engine,s,w,j,"history")=="fetched"
        calls=[]
        def handler(req):
            payload=json.loads(req.content)
            data=json.loads(payload["contents"][0]["parts"][0]["text"])
            assert data["text"]=="Rude words" and data["post_caption"]=="" and data["parent_text"]==""
            assert "Fixture Author" not in req.content.decode() and "stored-comment" not in req.content.decode()
            assert req.headers["x-goog-api-key"]=="A"*32
            calls.append(data)
            value=result(SimpleNamespace(comment_id=data["comment_id"],content_version=data["content_version"]))
            return httpx.Response(200,json={"modelVersion":"gemini-test-001","responseId":str(uuid4()),
                "usageMetadata":{"promptTokenCount":100,"candidatesTokenCount":20,"totalTokenCount":120},
                "candidates":[{"finishReason":"STOP","content":{"parts":[{"text":json.dumps(value)}]}}]})
        factory=lambda:httpx.Client(transport=httpx.MockTransport(handler))
        outcomes=[real_run.process_one(engine,s,w,j,"text",client_factory=factory) for _ in range(2)]
        assert sorted(outcomes)==["completed","unavailable"]
        assert len(calls)==1
        with Session(engine) as db:
            assert db.execute(text("SELECT count(*) FROM gemini_free_run_inputs WHERE job_id=:j"),{"j":j}).scalar_one()==2
            assert db.execute(text("SELECT count(*) FROM analysis_run_current WHERE job_id=:j"),{"j":j}).scalar_one()==2
            receipt=db.execute(text("""SELECT e.provider,e.total_usd FROM ai_cost_events e JOIN ai_cost_reservations r ON r.id=e.reservation_id
                WHERE r.job_id=:j"""),{"j":j}).one()
            assert receipt.provider=="gemini_free" and receipt.total_usd==0
            assert db.execute(text("SELECT status FROM analysis_runs WHERE job_id=:j"),{"j":j}).scalar_one()=="completed"
    finally:
        client.close();outsider.close()
