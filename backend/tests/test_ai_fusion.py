"""Fusion tests with real DB contracts and synthetic modality fixture results."""
import os
from datetime import datetime,timezone
from types import SimpleNamespace
from urllib.parse import urlsplit
from uuid import uuid4
import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from cryptography.fernet import Fernet
from app.ai_fusion import combine,register_fusion_config,process_one_fusion
from app.ai_results import digest,commit_result,current_results
from app.ai_text import prepare_text_stage
from app.ai_costs import reserve_call,mark_submitted,settle_usage
from app.batch_boundary import insert_batch
from app.comment_versions import persist_page
from app.processing_queue import claim_task
from app.run_orchestrator import reconcile_run
from app.config import get_settings
from app.db import get_engine
from app.models import CommentIngestionJob,SocialPost
from test_ingestion_integration import account,fixture_page
from test_ai_results import output

def component(stage,label,status="succeeded",severity="none"):
    return {"stage":stage,"status":status,"result_id":str(uuid4()),
        "payload":{"primary_label":label,"labels":[label],"severity":severity,
        "language":"bn","requires_review":severity in ("high","critical")}}

def test_fusion_preserves_harm_and_gaps_without_new_evidence():
    c=uuid4()
    safe=component("text","safe")
    image=component("image","safe")
    r=combine(c,1,[safe,image])
    assert r["primary_label"]=="safe" and r["coverage"]=="complete"
    threat=component("image","threat",severity="high")
    r=combine(c,1,[safe,threat])
    assert r["primary_label"]=="threat" and r["requires_review"] and r["coverage"]=="complete"
    missing={"stage":"video","status":"unavailable","result_id":None,"payload":None}
    r=combine(c,1,[safe,missing])
    assert r["primary_label"]=="uncertain" and r["coverage"]=="partial" and r["requires_review"]
    r=combine(c,1,[threat,missing])
    assert r["primary_label"]=="threat" and "uncertain" in r["labels"] and r["coverage"]=="partial"
    assert r["components"][1]["result_id"] is None
    assert r["derivation_kind"]=="deterministic_fusion"

@pytest.mark.skipif(os.getenv("SAFESPHERE_RUN_DB_TESTS")!="1",reason="Disposable PostgreSQL required")
def test_fusion_waits_for_real_components_and_invalidates_context():
    url=urlsplit(os.environ["DATABASE_URL"])
    assert url.hostname in ("localhost","127.0.0.1") and url.username=="safesphere_ci"
    settings=get_settings().model_copy(update={"facebook_token_encryption_key":Fernet.generate_key().decode()})
    client,w=account()
    other,ow=account()
    c,p=fixture_page(w,settings)
    engine=get_engine();now=datetime.now(timezone.utc)
    try:
        with Session(engine) as db:
            model=db.execute(text("""INSERT INTO model_registry(provider,model_id,revision,stage,capability_key,
                verification_source,verified_at,enabled) VALUES('ci-fixture',:m,'1','text',:hash,'synthetic only',now(),true)
                RETURNING id"""),{"m":str(uuid4()),"hash":digest("fusion-fixture")}).scalar_one()
            price=db.execute(text("""INSERT INTO ai_price_catalog(model_revision_id,mode,currency,rates,markup_eligible,
                source,effective_at,verified_at) VALUES(:m,'online','USD','{"input_tokens":"0.01"}',true,
                'synthetic only',now(),now()) RETURNING id"""),{"m":model}).scalar_one()
            members=persist_page(db,SimpleNamespace(workspace_id=w,connection_id=c,post_id=p),
                [{"id":"fusion-fixture","message":"সুন্দর দিন","attachment":{"media_type":"image","source_url":"https://scontent.fbcdn.net/fixture"}}],now).members
            comment,version,snapshot=members[0]
            job=CommentIngestionJob(workspace_id=w,connection_id=c,post_id=p,execution_kind="analysis",
                sync_mode="history",status="awaiting_analysis",pages_fetched=1)
            db.add(job);db.flush();j=job.id
            keys={"j":j,"w":w,"c":c,"p":p,"m":model,"key":digest("fusion-fixture")}
            db.execute(text("""INSERT INTO analysis_runs(job_id,workspace_id,connection_id,post_id,profile,
                configuration_key,status,budget_approved) VALUES(:j,:w,:c,:p,'real',:key,'active',true)"""),keys)
            db.execute(text("""INSERT INTO analysis_run_models(job_id,stage,model_revision_id,prompt_key,policy_key,extractor_key)
                VALUES(:j,'text',:m,:key,:key,:key)"""),keys)
            db.execute(text("INSERT INTO ai_workspace_budgets(workspace_id,cap_usd,approved_at) VALUES(:w,10,now())"),keys)
            db.execute(text("""INSERT INTO ai_run_budgets(job_id,workspace_id,connection_id,post_id,cap_usd,approved_at)
                VALUES(:j,:w,:c,:p,10,now())"""),keys)
            register_fusion_config(db,j)
            batch=insert_batch(db,job,members,now,lane="history",page_number=1)
            db.commit()
        assert process_one_fusion(engine,w,j)=="idle"
        assert process_one_fusion(engine,ow,j)=="idle"
        task=claim_task(engine,"text",workspace_id=w,job_id=j,real_only=True)
        ident,_=prepare_text_stage(engine,task["id"],task["lease_owner"])
        rid=reserve_call(engine,ident,task["lease_owner"],price_id=price,max_units={"input_tokens":10})
        assert mark_submitted(engine,ident,task["lease_owner"],rid)
        event=settle_usage(engine,w,rid,provider_request_id=str(uuid4()),actual_units={"input_tokens":5})
        assert commit_result(engine,ident,task["lease_owner"],output(comment,version),cost_event_id=event)
        assert process_one_fusion(engine,w,j)=="idle"
        # Simulate a terminal media failure, not a successful classification.
        from app.processing_queue import settle_task
        media=claim_task(engine,"image",workspace_id=w,job_id=j,real_only=True)
        assert settle_task(engine,media["id"],media["lease_owner"],success=False,retryable=False)
        assert process_one_fusion(engine,w,j)=="completed"
        with Session(engine) as db:
            results={r["stage"]:r for r in current_results(db,w,c,p,j,comment)}
            assert set(results)=={"text","fusion"}
            assert results["fusion"]["payload"]["primary_label"]=="uncertain"
            assert results["fusion"]["outcome"]=="partial"
            assert db.execute(text("""SELECT count(*) FROM ai_cost_events e JOIN ai_cost_reservations r
                ON r.id=e.reservation_id WHERE r.job_id=:j"""),keys).scalar_one()==1
            assert db.get(CommentIngestionJob,j).status=="failed" # truthful partial history
            assert current_results(db,ow,c,p,j,comment)==[]
            db.get(SocialPost,p).caption="Changed context"
            db.commit()
        with Session(engine) as db:
            assert current_results(db,w,c,p,j,comment)==[]
    finally:
        client.close();other.close()
