"""SS-012 contract tests; no actual model or production analysis."""
import os
from uuid import uuid4
from datetime import datetime,timezone
from types import SimpleNamespace
from urllib.parse import urlsplit
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import text,select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from app.ai_results import StageOutput,prepare_stage,commit_result,reuse_result,current_results,digest
from app.ai_text import TextStageOutput,prepare_text_stage,build_input,validate_against_input
from app.ai_costs import reserve_call,mark_submitted,mark_ambiguous,settle_usage,release_unsubmitted,calculate
from decimal import Decimal
from concurrent.futures import ThreadPoolExecutor
from app.processing_queue import claim_task,settle_task
from app.run_orchestrator import reconcile_run
from app.batch_boundary import insert_batch
from app.comment_versions import persist_page
from app.config import get_settings
from app.db import get_engine
from app.models import CommentIngestionJob,SocialComment
from test_ingestion_integration import account,fixture_page

def output(comment,version,stage="text",**changes):
    return {"comment_id":str(comment),"content_version":version,"stage":stage,"language":"bn",
            "primary_label":"safe","labels":["safe"],"severity":"none","explanation":"Synthetic contract fixture",
            "coverage":"complete","requires_review":False,"target_type":"none","speech_context":"neutral",
            "uncertainty":"low","context_required":False,"evidence_spans":[],**changes}

def test_strict_stage_output():
    comment=uuid4()
    assert TextStageOutput.model_validate(output(comment,1)).coverage=="complete"
    for changes in ({"unknown":True},{"content_version":"1"},{"comment_id":"bad"},{"coverage":"partial"},
                    {"labels":["safe","safe"]},{"primary_label":"threat"},{"severity":"critical"},
                    {"primary_label":"uncertain","labels":["uncertain"]}):
        with pytest.raises(ValueError):
            TextStageOutput.model_validate(output(comment,1,**changes))
    assert digest({"a":1,"b":2})==digest({"b":2,"a":1})
    assert digest("a")!=digest("b")

@pytest.mark.skipif(os.getenv("SAFESPHERE_RUN_DB_TESTS")!="1",reason="Disposable CI database required")
def test_real_result_scope_reuse_fences_and_barrier():
    url=urlsplit(os.environ["DATABASE_URL"])
    assert url.hostname in ("localhost","127.0.0.1") and url.username=="safesphere_ci"
    settings=get_settings().model_copy(update={"facebook_token_encryption_key":Fernet.generate_key().decode()})
    client,w=account()
    other,ow=account()
    c,p=fixture_page(w,settings)
    engine=get_engine()
    now=datetime.now(timezone.utc)
    with Session(engine) as db:
        model=db.execute(text("""INSERT INTO model_registry(provider,model_id,revision,stage,capability_key,
            verification_source,verified_at,enabled) VALUES('ci-fixture',:model,'1','text',:hash,
            'disposable contract fixture, not a real provider',now(),true) RETURNING id"""),
            {"model":str(uuid4()),"hash":digest("capability")}).scalar_one()
        price=db.execute(text("""INSERT INTO ai_price_catalog(model_revision_id,mode,currency,rates,markup_eligible,
            source,effective_at,verified_at) VALUES(:m,'online','USD','{"input_tokens":"0.01"}',true,
            'synthetic test rate, not provider price',now(),now()) RETURNING id"""),{"m":model}).scalar_one()
        db.execute(text("INSERT INTO ai_workspace_budgets(workspace_id,cap_usd,approved_at) VALUES(:w,1,now())"),{"w":w})
        members=persist_page(db,SimpleNamespace(workspace_id=w,connection_id=c,post_id=p),
                             [{"id":"ai-test","message":"সুন্দর দিন"}],now).members
        comment,version,_=members[0]
        db.commit()
    def run(members,profile="real",policy="policy"):
        with Session(engine) as db:
            job=CommentIngestionJob(workspace_id=w,connection_id=c,post_id=p,
                execution_kind="analysis",sync_mode="history",status="awaiting_analysis",pages_fetched=1)
            db.add(job);db.flush()
            db.execute(text("""INSERT INTO analysis_runs(job_id,workspace_id,connection_id,post_id,profile,
                configuration_key,status,budget_approved) VALUES(:j,:w,:c,:p,:profile,:key,'active',true)"""),
                {"j":job.id,"w":w,"c":c,"p":p,"profile":profile,"key":digest("config")})
            db.execute(text("""INSERT INTO analysis_run_models(job_id,stage,model_revision_id,prompt_key,policy_key,extractor_key)
                VALUES(:j,'text',:model,:prompt,:policy,:extractor)"""),
                {"j":job.id,"model":model,"prompt":digest("prompt"),"policy":digest(policy),"extractor":digest("extractor")})
            db.execute(text("""INSERT INTO ai_run_budgets(job_id,workspace_id,connection_id,post_id,cap_usd,approved_at)
                VALUES(:j,:w,:c,:p,100,now())"""),{"j":job.id,"w":w,"c":c,"p":p})
            batch=insert_batch(db,job,members,now,lane="history",page_number=1)
            ident=job.id;db.commit()
            return ident,batch
    def claimed():
        task=claim_task(engine,"text",workspace_id=w,real_only=True)
        assert task is not None
        return task
    def prepare(task,context="context"):
        prepared=prepare_text_stage(engine,task["id"],task["lease_owner"])
        return prepared[0] if prepared else None
    def metered(task,identity):
        rid=reserve_call(engine,identity,task["lease_owner"],price_id=price,max_units={"input_tokens":10})
        assert rid
        assert reserve_call(engine,identity,task["lease_owner"],price_id=price,max_units={"input_tokens":"10"})==rid
        assert mark_submitted(engine,identity,task["lease_owner"],rid)
        assert not mark_submitted(engine,identity,task["lease_owner"],rid)
        assert mark_ambiguous(engine,w,rid)
        assert not release_unsubmitted(engine,w,rid)
        assert settle_usage(engine,ow,rid,provider_request_id="wrong",actual_units={"input_tokens":5}) is None
        request=str(uuid4())
        event=settle_usage(engine,w,rid,provider_request_id=request,actual_units={"input_tokens":5})
        assert event and settle_usage(engine,w,rid,provider_request_id=request,actual_units={"input_tokens":"5"})==event
        with pytest.raises(ValueError,match="Conflicting actual usage"):
            settle_usage(engine,w,rid,provider_request_id=request,actual_units={"input_tokens":6})
        with Session(engine) as db:
            cost=db.execute(text("SELECT direct_usd,markup_usd,total_usd FROM ai_cost_events WHERE id=:e"),{"e":event}).one()
            assert tuple(cost)==(Decimal("0.05"),Decimal("0.015"),Decimal("0.065"))
        return event
    def view(job,workspace=w):
        with Session(engine) as db:
            return current_results(db,workspace,c,p,job,comment)
    def bare_writer(db,row):
        db.execute(text("""UPDATE analysis_batch_stages SET status='succeeded' WHERE batch_id=:batch_id
            AND comment_id=:comment_id AND content_version=:content_version AND stage=:pool"""),row)
    j,b=run(members)
    assert reconcile_run(engine,j)==0
    assert claim_task(engine,"text",workspace_id=w,synthetic_only=True) is None
    task=claimed();identity=prepare(task)
    assert identity and prepare_stage(engine,task["id"],"wrong",input_hash=digest("prepared"),context_hash=digest("context")) is None
    assert not reuse_result(engine,identity,task["lease_owner"])
    # Atomic cap: simultaneous reservations of 0.65 each cannot spend 1.30
    # against a workspace cap of 1.00. The failed attempt blocks the run.
    def reserve(key):
        return reserve_call(engine,identity,task["lease_owner"],price_id=price,
                            max_units={"input_tokens":50},call_key=key)
    with ThreadPoolExecutor(max_workers=2) as pool:
        reservations=list(pool.map(reserve,["concurrent-a","concurrent-b"]))
    accepted=[rid for rid in reservations if rid]
    assert len(accepted)==1
    assert release_unsubmitted(engine,w,accepted[0])
    with Session(engine) as db:
        state=db.execute(text("SELECT reserved_usd,spent_usd FROM ai_workspace_budgets WHERE workspace_id=:w"),{"w":w}).one()
        assert tuple(state)==(Decimal(0),Decimal(0))
        assert not db.execute(text("SELECT budget_approved FROM analysis_runs WHERE job_id=:j"),{"j":j}).scalar_one()
        db.execute(text("UPDATE ai_workspace_budgets SET cap_usd=100 WHERE workspace_id=:w"),{"w":w})
        db.execute(text("UPDATE analysis_runs SET budget_approved=true WHERE job_id=:j"),{"j":j})
        db.commit()
    with pytest.raises(ValueError,match="actual usage receipt"):
        commit_result(engine,identity,task["lease_owner"],output(comment,version),cost_event_id=uuid4())
    cost= metered(task,identity)
    with pytest.raises(ValueError,match="matching result receipt"):
        settle_task(engine,task["id"],task["lease_owner"],success=True,writer=bare_writer)
    with pytest.raises(ValueError,match="Mismatched"):
        commit_result(engine,identity,task["lease_owner"],output(uuid4(),version),cost_event_id=cost)
    assert commit_result(engine,identity,task["lease_owner"],output(comment,version),cost_event_id=cost)
    assert not commit_result(engine,identity,task["lease_owner"],output(comment,version),cost_event_id=cost)
    assert view(j)[0]["payload"]["primary_label"]=="safe"
    assert view(j,ow)==[]
    assert reconcile_run(engine,j)==1
    with Session(engine) as db:
        assert db.get(CommentIngestionJob,j).status=="completed"
        with pytest.raises(IntegrityError):
            db.execute(text("UPDATE ai_stage_results SET payload='{}' WHERE comment_id=:id"),{"id":comment})
        db.rollback()
    j2,_=run(members)
    task=claimed();identity2=prepare(task)
    assert identity2.reuse_key==identity.reuse_key
    assert reuse_result(engine,identity2,task["lease_owner"])
    assert view(j2)[0]["reused"] is True
    assert reconcile_run(engine,j2)==1
    j3,_=run(members,policy="changed")
    task=claimed();identity3=prepare(task)
    assert identity3.reuse_key!=identity.reuse_key
    assert not reuse_result(engine,identity3,task["lease_owner"])
    cost3=metered(task,identity3)
    # Edit between claim and completion: old result cannot become current.
    with Session(engine) as db:
        newer=persist_page(db,SimpleNamespace(workspace_id=w,connection_id=c,post_id=p),
                           [{"id":"ai-test","message":"edited"}],now).members
        db.commit()
    assert not commit_result(engine,identity3,task["lease_owner"],output(comment,version),cost_event_id=cost3)
    assert view(j)==[] and view(j2)==[] and view(j3)==[]
    assert reconcile_run(engine,j3)==1
    j4,_=run(newer)
    task=claimed();identity4=prepare(task)
    assert identity4.content_version==version+1
    partial=output(comment,version+1,primary_label="uncertain",labels=["uncertain"],
                   severity="low",coverage="partial",requires_review=True)
    cost4=metered(task,identity4)
    assert commit_result(engine,identity4,task["lease_owner"],partial,cost_event_id=cost4)
    assert reconcile_run(engine,j4)==1
    j5,_=run(newer)
    task=claimed();identity5=prepare(task)
    assert not reuse_result(engine,identity5,task["lease_owner"])
    cost5=metered(task,identity5)
    assert commit_result(engine,identity5,task["lease_owner"],output(comment,version+1),cost_event_id=cost5)
    assert reconcile_run(engine,j5)==1
    with Session(engine) as db:
        totals=db.execute(text("SELECT reserved_usd,spent_usd FROM ai_workspace_budgets WHERE workspace_id=:w"),{"w":w}).one()
        assert tuple(totals)==(Decimal(0),Decimal("0.260"))
        assert db.execute(text("""SELECT count(*) FROM ai_cost_events e JOIN ai_cost_reservations r ON r.id=e.reservation_id
            WHERE r.workspace_id=:w"""),{"w":w}).scalar_one()==4
    # A caption change invalidates current contextual results without
    # inventing a new source comment version.
    from app.models import SocialPost
    with Session(engine) as db:
        db.get(SocialPost,p).caption="Changed context"
        db.commit()
    assert view(j5)==[]
    j6,_=run(newer)
    task=claimed();identity6=prepare(task)
    assert identity6.reuse_key!=identity5.reuse_key
    assert not reuse_result(engine,identity6,task["lease_owner"])
    rid=reserve_call(engine,identity6,task["lease_owner"],price_id=price,max_units={"input_tokens":10},call_key="context-probe")
    assert rid
    with Session(engine) as db:
        db.get(SocialPost,p).caption="Second context change"
        db.commit()
    assert not mark_submitted(engine,identity6,task["lease_owner"],rid)
    assert release_unsubmitted(engine,w,rid)
    fresh=prepare(task)
    assert fresh.context_hash!=identity6.context_hash
    event=metered(task,fresh)
    with Session(engine) as db:
        db.get(SocialPost,p).caption="Third context change"
        db.commit()
    with pytest.raises(ValueError,match="Text context changed"):
        commit_result(engine,fresh,task["lease_owner"],output(comment,version+1),cost_event_id=event)
    assert not view(j6)
    assert settle_task(engine,task["id"],task["lease_owner"],success=False,retryable=False)
    assert reconcile_run(engine,j6)==1
    client.close();other.close()

def test_exact_decimal_and_markup():
    assert calculate({"input_tokens":"0.000000123456","audio_seconds":"0.01"},
                     {"input_tokens":1000,"audio_seconds":"0.5"},True)==(
                         Decimal("0.005123456"),Decimal("0.0015370368"),Decimal("0.0066604928"))
    assert calculate({"requests":"100"},{"requests":1},False)==(Decimal(100),Decimal(0),Decimal(100))
    assert calculate({"requests":"100"},{"requests":1},True)==(Decimal(100),Decimal(30),Decimal(130))
    for bad in (0.5,True,"NaN","-1","1e-2","Infinity"):
        with pytest.raises(ValueError):
            calculate({"input_tokens":"0.01"},{"input_tokens":bad},True)
    with pytest.raises(ValueError,match="Unit missing"):
        calculate({"input_tokens":"0.01"},{"images":1},True)

