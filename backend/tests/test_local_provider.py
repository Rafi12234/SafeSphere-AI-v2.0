"""Local inference contracts and database preflight. No network or external data."""
import json,os
from dataclasses import replace
from types import SimpleNamespace
from uuid import uuid4
from decimal import Decimal
import httpx,pytest
from app import local_provider as lp,a1_provider as a1,a2_provider as a2
from app.ai_text import build_input
from app.provider_projection import project
from test_a1_provider import result
from test_a2_provider import fixture
def settings(**kw):
    return SimpleNamespace(**{"ai_real_provider":"ollama_local","ai_local_inference_enabled":True,"ai_local_inference_isolated":True,
        "ai_a1_microbatch_size":1,"ai_a1_async_batch_size":0,"ai_a1_async_batch_transfer_approved":False,"ai_a1_escalation_enabled":False,
        "ai_a1_enabled":True,"ai_a1_data_transfer_approved":True,**kw})
MODEL="fixture:local";REV="a"*64
def test_local_text_exact_identity_and_usage():
    ident=SimpleNamespace(comment_id=uuid4(),content_version=7)
    a=a1.ApprovedConfig(MODEL,uuid4(),32768,1024,uuid4(),uuid4(),lp.PROVIDER,REV)
    body=a1.request_body(ident,build_input("Synthetic sample"),a)
    seen=[]
    def handler(req):
        seen.append(str(req.url))
        if req.url.path.endswith("/tags"):return httpx.Response(200,json={"models":[{"name":MODEL,"model":MODEL,"digest":REV}]})
        v=json.loads(req.content);d=json.loads(v["messages"][1]["content"])
        assert d["comment_id"]!=str(ident.comment_id) and d["content_version"]==1
        assert v["format"] and not v["stream"] and "tools" not in v
        alias=SimpleNamespace(comment_id=d["comment_id"],content_version=1)
        return httpx.Response(200,json={"model":MODEL,"done":True,"done_reason":"stop","prompt_eval_count":100,"eval_count":20,"message":{"role":"assistant","content":json.dumps(result(alias))}})
    rid=uuid4()
    receipt,units,value=lp.run(settings(),body,a,rid,client_factory=lambda:httpx.Client(transport=httpx.MockTransport(handler)))
    assert receipt=="local_"+str(rid) and units=={"input_tokens":100,"cached_input_tokens":0,"output_tokens":20}
    assert value["comment_id"]==str(ident.comment_id) and value["content_version"]==7
    assert seen==[lp.ROOT+"tags",lp.ROOT+"chat",lp.ROOT+"tags"]
    assert a1.configured(settings()) and not a1.configured(settings(ai_local_inference_isolated=False))
    assert not a1.configured(settings(ai_a1_microbatch_size=2))
def test_local_media_and_wrong_reference():
    for kind in ("image","gif","video"):
        ident,prepared,a=fixture(kind)
        a=replace(a,model_id=MODEL,provider=lp.PROVIDER,revision=REV)
        payload,restore=lp.body_for(a2.request_body(ident,prepared,a),a)
        assert payload["messages"][1]["images"]
        assert str(ident.comment_id) not in json.dumps(payload)
        with pytest.raises(ValueError):restore({"comment_id":str(ident.comment_id),"content_version":1})
    assert not lp.model_ok("example:cloud",REV)
    assert lp.price_ok(lp.PROVIDER,MODEL,REV,{"input_tokens":Decimal(0)},False)
    assert not lp.price_ok(lp.PROVIDER,MODEL,REV,{"input_tokens":Decimal("0.1")},False)
def test_digest_change_prevents_payload_dispatch():
    ident=SimpleNamespace(comment_id=uuid4(),content_version=1)
    a=a1.ApprovedConfig(MODEL,uuid4(),32768,1024,uuid4(),uuid4(),lp.PROVIDER,REV)
    body=a1.request_body(ident,build_input("Synthetic sample"),a)
    def handler(req):
        assert req.url.path.endswith("/tags")
        return httpx.Response(200,json={"models":[{"name":MODEL,"model":MODEL,"digest":"b"*64}]})
    with pytest.raises(ValueError):lp.run(settings(),body,a,uuid4(),client_factory=lambda:httpx.Client(transport=httpx.MockTransport(handler)))
@pytest.mark.skipif(os.getenv("SAFESPHERE_RUN_DB_TESTS")!="1",reason="Disposable PostgreSQL required")
def test_database_preflight():
    from app.database_preflight import inspect,scope_counts,EXPECTED_HEAD
    from app.db import get_engine
    from app.config import get_settings
    from app.comment_versions import persist_page
    from sqlalchemy import text
    from sqlalchemy.orm import Session
    from datetime import datetime,timezone
    from cryptography.fernet import Fernet
    from test_ingestion_integration import account,fixture_page
    from urllib.parse import urlsplit
    url=urlsplit(os.environ["DATABASE_URL"])
    assert url.hostname in ("localhost","127.0.0.1") and url.username=="safesphere_ci"
    engine=get_engine()
    client,w=account()
    try:
        s=get_settings().model_copy(update={"facebook_token_encryption_key":Fernet.generate_key().decode()})
        c,p=fixture_page(w,s)
        with Session(engine) as db:
            persist_page(db,SimpleNamespace(workspace_id=w,connection_id=c,post_id=p),
                [{"id":"preflight-fixture","message":"Synthetic fixture","author_provider_id":"synthetic-author","author_name":"Synthetic"}],datetime.now(timezone.utc))
            db.commit()
        with engine.connect() as db:
            r=inspect(db)
            assert r["schema_revision"]==[EXPECTED_HEAD],r
            assert not r["missing_tables"] and not r["missing_views"],r
            assert not r["invalid_indexes"] and not r["unvalidated_foreign_keys"],r
            clean=scope_counts(db,w)
            assert clean and not any(clean.values()),clean
            # Other tests deliberately seed incomplete historical fixtures.
            # Do not assume the shared CI database has no data defects.
            # Check that global readiness still fails closed on any defect.
            expected=not r["unvalidated_constraints"] and not any(r["scope_checks"].values())
            assert r["schema_and_checked_links_ready"]==expected,r
        # Create a missing-current-version condition in an isolated transaction
        # and roll it back; prove the check actually detects this inconsistency.
        with engine.begin() as db:
            db.execute(text("UPDATE social_comments SET current_version=current_version+1 WHERE workspace_id=:w"),{"w":w})
            assert scope_counts(db,w)["missing_current_version"]==1
            db.rollback()
    finally:client.close()
