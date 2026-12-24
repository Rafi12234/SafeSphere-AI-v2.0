import os
from uuid import uuid4
import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from cryptography.fernet import Fernet
from app import auth,privacy
from app.config import get_settings
from app.db import get_engine
from test_ingestion_integration import account,fixture_page,ORIGIN

@pytest.mark.skipif(os.getenv("SAFESPHERE_RUN_DB_TESTS")!="1",reason="Disposable PostgreSQL required")
def test_shared_auth_limits_no_plain_email(monkeypatch):
    c,w=account()
    email=c.get("/auth/me").json()["email"]
    s=get_settings().model_copy(update={"security_hardening_enabled":True,"auth_account_limit":2,"auth_login_global_limit":200})
    monkeypatch.setattr(auth,"get_settings",lambda:s)
    try:
        for _ in range(2):
            assert c.post("/auth/login",headers={"Origin":ORIGIN},json={"email":email,"password":"wrong"}).status_code==401
        result=c.post("/auth/login",headers={"Origin":ORIGIN},json={"email":email,"password":"safe-test-password-123456"})
        assert result.status_code==429
        assert result.headers["Retry-After"]=="900"
        with Session(get_engine()) as db:
            assert db.execute(text("SELECT count(*) FROM auth_attempt_buckets WHERE key_hash=:email"),{"email":email}).scalar_one()==0
    finally:c.close()

@pytest.mark.skipif(os.getenv("SAFESPHERE_RUN_DB_TESTS")!="1",reason="Disposable PostgreSQL required")
def test_deletion_inventory_scope_and_modern_dependencies():
    s=get_settings().model_copy(update={"facebook_token_encryption_key":Fernet.generate_key().decode()})
    c,w=account();other,ow=account();conn,p=fixture_page(w,s);oc,op=fixture_page(ow,s)
    path=f"/lifecycle/connections/{conn}/deletion-review"
    try:
        assert other.get(path).status_code==404
        assert c.get(path).json()["operator_review_required"] is False
        with Session(get_engine()) as db:
            actor=db.execute(text("SELECT user_id FROM workspace_memberships WHERE workspace_id=:w AND role='owner'"),{"w":w}).scalar_one()
            db.execute(text("""INSERT INTO a5_turns(workspace_id,connection_id,actor_user_id,request_id,request_hash,server,tool,arguments,mode,status,retention_until)
              VALUES(:w,:c,:a,:r,:hash,'social','list_posts','{}','local','expired',now()-interval '1 day')"""),
              {"w":w,"c":conn,"a":actor,"r":uuid4(),"hash":"a"*64});db.commit()
        inventory=c.get(path).json()
        assert inventory["dependency_present"]["copilot_turns"] and inventory["operator_review_required"]
        assert not inventory["backup_erasure_verified"]
        deletion=c.post(f"/lifecycle/connections/{conn}/deletion-requests",json={"password":"safe-test-password-123456"},headers={"Origin":ORIGIN})
        assert deletion.status_code==202,deletion.text
        result=c.post(f"/lifecycle/connections/{conn}/deletion-requests/{deletion.json()['id']}/complete",json={"password":"safe-test-password-123456","confirmation":"DELETE LOCAL PAGE DATA"},headers={"Origin":ORIGIN})
        assert result.status_code==409
        assert c.get(path).json()["operator_review_required"]
    finally:c.close();other.close()
