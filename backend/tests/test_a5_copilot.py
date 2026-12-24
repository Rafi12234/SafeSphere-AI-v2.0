import os,json
from uuid import uuid4
import pytest,httpx
from sqlalchemy import text
from sqlalchemy.orm import Session
from cryptography.fernet import Fernet
from app import mcp_tools,a5_api,a5_copilot,a5_provider
from app.config import get_settings
from app.ai_results import digest
from decimal import Decimal
from app.db import get_engine
from test_ingestion_integration import account,fixture_page,ORIGIN

def test_a5_output_cannot_invent_refs_or_actions():
    assert a5_provider.validate({"indices":[0],"focus":["review_evidence"]},1)["indices"]==[0]
    for value in ({"indices":[1],"focus":["review_evidence"]},{"indices":[True],"focus":["review_evidence"]},
                  {"indices":[0],"focus":["send_report"]},{"indices":[0],"focus":["review_evidence"],"action":"send"}):
        with pytest.raises(ValueError):a5_provider.validate(value,1)
    assert a5_copilot.model_cards([{"id":"private","text":"untrusted","author_display_name":"private","source_url":"private"}])==[{"text":"untrusted"}]

@pytest.mark.skipif(os.getenv("SAFESPHERE_RUN_DB_TESTS")!="1",reason="Disposable PostgreSQL required")
def test_local_turn_scope_idempotency_stale_and_paid_gate(monkeypatch):
    s=get_settings().model_copy(update={"ai_mcp_enabled":True,"ai_copilot_enabled":True,"facebook_token_encryption_key":Fernet.generate_key().decode()})
    monkeypatch.setattr(mcp_tools,"get_settings",lambda:s);monkeypatch.setattr(a5_api,"get_settings",lambda:s)
    client,w=account();other,ow=account();c,p=fixture_page(w,s);fixture_page(ow,s)
    with Session(get_engine()) as db:
        db.execute(text("UPDATE social_connections SET retention_days=7 WHERE id=:id"),{"id":c});db.commit()
    req={"request_id":str(uuid4()),"server":"social","tool":"list_posts","arguments":{},"question":"Which posts are stored?","mode":"local"}
    path="/copilot/turns"
    assert client.get("/copilot/availability").json()["ai"] is False
    assert client.post(path,json={**req,"mode":"ai","max_charge_usd":"1"},headers={"Origin":ORIGIN}).status_code==409
    result=client.post(path,json=req,headers={"Origin":ORIGIN});assert result.status_code==202,result.text
    ident=result.json()["id"]
    assert client.post(path,json=req,headers={"Origin":ORIGIN}).json()["id"]==ident
    assert other.get(path+"/"+ident).status_code==404
    assert a5_copilot.process_one(get_engine(),s)=="ready"
    answer=client.get(path+"/"+ident);assert answer.status_code==200,answer.text
    assert answer.json()["references"][0]["id"]==str(p)
    with Session(get_engine()) as db:
        assert db.execute(text("SELECT question IS NULL FROM a5_turns WHERE id=:id"),{"id":ident}).scalar_one()
        db.execute(text("UPDATE social_posts SET caption='changed' WHERE id=:id"),{"id":p});db.commit()
    assert client.get(path+"/"+ident).status_code==409
    client.close();other.close()

@pytest.mark.skipif(os.getenv("SAFESPHERE_RUN_DB_TESTS")!="1",reason="Disposable PostgreSQL required")
def test_a5_paid_fixture_actual_receipt_and_ambiguity(monkeypatch):
    s=get_settings().model_copy(update={"ai_mcp_enabled":True,"ai_copilot_enabled":True,"ai_a5_enabled":True,
        "ai_a5_data_transfer_approved":True,"ai_openai_api_key":"fixture-key","facebook_token_encryption_key":Fernet.generate_key().decode()})
    monkeypatch.setattr(mcp_tools,"get_settings",lambda:s);monkeypatch.setattr(a5_api,"get_settings",lambda:s)
    client,w=account();c,p=fixture_page(w,s);engine=get_engine()
    try:
        with Session(engine) as db:
            db.execute(text("UPDATE social_connections SET retention_days=7 WHERE id=:id"),{"id":c})
            name="fixture-copilot-"+uuid4().hex
            model=db.execute(text("""INSERT INTO model_registry(provider,model_id,revision,stage,capability_key,verification_source,verified_at,enabled)
                VALUES('openai',:n,'1','copilot',:hash,'synthetic',now(),true) RETURNING id"""),{"n":name,"hash":digest("fixture")}).scalar_one()
            price=db.execute(text("""INSERT INTO ai_price_catalog(model_revision_id,mode,currency,rates,markup_eligible,source,effective_at,verified_at)
                VALUES(:m,'online','USD','{"input_tokens":"0.00001","cached_input_tokens":"0.000001","output_tokens":"0.00002"}',true,'fixture',now(),now()) RETURNING id"""),{"m":model}).scalar_one()
            owner=db.execute(text("SELECT user_id FROM workspace_memberships WHERE workspace_id=:w AND role='owner'"),{"w":w}).scalar_one()
            db.execute(text("""INSERT INTO ai_copilot_approvals(model_revision_id,price_id,prompt_key,evaluation_artifact_hash,max_input_tokens,max_output_tokens,approved_at,expires_at)
                VALUES(:m,:p,:key,:key,32768,1024,now(),now()+interval '1 day')"""),{"m":model,"p":price,"key":a5_provider.PROMPT_KEY})
            db.execute(text("""INSERT INTO ai_copilot_transfer_approvals(workspace_id,connection_id,approved_by,prompt_key,approved_at,expires_at)
                VALUES(:w,:c,:u,:key,now(),now()+interval '1 day')"""),{"w":w,"c":c,"u":owner,"key":a5_provider.PROMPT_KEY})
            db.execute(text("INSERT INTO ai_workspace_budgets(workspace_id,cap_usd,approved_at) VALUES(:w,10,now()) ON CONFLICT(workspace_id) DO UPDATE SET cap_usd=10"),{"w":w})
            db.commit()
        s=s.model_copy(update={"ai_a5_model_revision":str(model)})
        assert client.get("/copilot/availability").json()["ai"] is True
        req={"request_id":str(uuid4()),"server":"social","tool":"list_posts","arguments":{},"question":"Which posts are stored?","mode":"ai","max_charge_usd":"1"}
        response=client.post("/copilot/turns",json=req,headers={"Origin":ORIGIN});assert response.status_code==202,response.text
        ident=response.json()["id"];calls=[]
        def handler(request):
            data=json.loads(request.content);calls.append(data)
            assert data["tools"]==[] and data["store"] is False
            assert str(p) not in data["input"][1]["content"]
            return httpx.Response(200,json={"id":"resp_"+uuid4().hex,"model":name,"service_tier":"default","status":"completed",
                "usage":{"input_tokens":100,"input_tokens_details":{"cached_tokens":20},"output_tokens":40,"output_tokens_details":{"reasoning_tokens":0},"total_tokens":140},
                "output":[{"type":"message","role":"assistant","status":"completed","content":[{"type":"output_text","text":json.dumps({"indices":[0],"focus":["review_evidence"]})}]}]})
        assert a5_copilot.process_one(engine,s,client_factory=lambda:httpx.Client(transport=httpx.MockTransport(handler)))=="settled"
        assert len(calls)==1 and client.get("/copilot/turns/"+ident).json()["status"]=="ready"
        with Session(engine) as db:
            assert db.execute(text("SELECT total_usd FROM ai_copilot_cost_events WHERE turn_id=:id"),{"id":ident}).scalar_one()==Decimal("0.002106")
            assert db.execute(text("SELECT reserved_usd FROM ai_workspace_budgets WHERE workspace_id=:w"),{"w":w}).scalar_one()==0
            from app.billing import summary
            recorded=summary(db,w)
            assert recorded["reconciled"] and Decimal(recorded["actual_usd"])==Decimal("0.002106")
            assert Decimal(next(x for x in recorded["agents"] if x["agent"]=="A5")["actual_usd"])==Decimal("0.002106")
        req["request_id"]=str(uuid4())
        queued=client.post("/copilot/turns",json=req,headers={"Origin":ORIGIN});assert queued.status_code==202,queued.text
        def lost(request):raise httpx.ReadTimeout("fixture ambiguity")
        assert a5_copilot.process_one(engine,s,client_factory=lambda:httpx.Client(transport=httpx.MockTransport(lost)))=="ambiguous"
        assert client.get("/copilot/turns/"+queued.json()["id"]).json()["status"]=="ambiguous"
        assert a5_copilot.process_one(engine,s)=="idle"
    finally:client.close()
