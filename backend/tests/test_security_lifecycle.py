import os
from uuid import uuid4, UUID
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session
from app.main import app
from app.config import get_settings
from app.db import get_engine
from app.models import SocialConnection, CommentIngestionJob
from app import ingestion
from cryptography.fernet import Fernet
from app.facebook_service import encrypt_page_token
from app.models import SocialPost, SocialComment

pytestmark = pytest.mark.skipif(os.getenv("SAFESPHERE_RUN_DB_TESTS") != "1", reason="Disposable PG only")
ORIGIN = "http://localhost:3000"
PASSWORD = "safe-test-password-123456"
HEADERS = {"Origin": ORIGIN}

def account():
    client = TestClient(app, base_url=ORIGIN)
    result = client.post("/auth/register", headers=HEADERS, json={
        "email": uuid4().hex + "@example.org", "password": PASSWORD, "display_name": "CI owner"})
    assert result.status_code == 201, result.text
    return client, UUID(result.json()["workspace_id"])

def test_cookie_revoked_after_logout_and_origin_required():
    client, _ = account()
    cookie = client.cookies.get(get_settings().cookie_name)
    assert client.post("/auth/logout").status_code == 403
    assert client.get("/auth/me").status_code == 200
    assert client.post("/auth/logout", headers=HEADERS).status_code == 200
    client.cookies.set(get_settings().cookie_name, cookie)
    rejected = client.get("/auth/me")
    assert rejected.status_code == 401
    assert "Max-Age=0" in rejected.headers["set-cookie"]
    client.close()

def test_retention_and_deletion_request_are_scoped_and_cancel_work(monkeypatch):
    client, workspace = account()
    outsider, _ = account()
    settings = get_settings().model_copy(update={"comment_ingestion_enabled": True,
        "facebook_token_encryption_key": Fernet.generate_key().decode()})
    monkeypatch.setattr(ingestion, "get_settings", lambda: settings)
    cid, pid = uuid4(), uuid4()
    with Session(get_engine()) as db:
        db.add(SocialConnection(id=cid, workspace_id=workspace, provider="facebook",
            provider_account_id="100"+uuid4().hex[:12], display_name="CI Page",
            status="connected", capabilities={"selected": True}, encrypted_token=encrypt_page_token("ci",settings),
            is_demo=False))
        db.flush()
        db.add(SocialPost(id=pid, workspace_id=workspace, connection_id=cid, provider_post_id="123_456", is_demo=False))
        db.commit()
    url = "/lifecycle/connections/" + str(cid)
    assert client.get(url).json()["retention_days"] is None
    assert outsider.get(url).status_code == 404
    assert client.put(url+"/retention", headers=HEADERS, json={"days":30,"password":"incorrect"}).status_code == 403
    assert client.put(url+"/retention", headers=HEADERS, json={"days":30,"password":PASSWORD}).status_code == 200
    job = client.post("/ingestion/jobs",headers=HEADERS,json={"post_ids":[str(pid)]})
    assert job.status_code == 202, job.text
    first = client.post(url+"/deletion-requests",headers=HEADERS,json={"password":PASSWORD})
    assert first.status_code == 202, first.text
    assert first.json()["data_deleted"] is False
    second = client.post(url+"/deletion-requests",headers=HEADERS,json={"password":PASSWORD})
    assert second.json()["id"] == first.json()["id"]
    assert client.get(url).json()["retention_days"] == 30
    with Session(get_engine()) as db:
        conn = db.get(SocialConnection,cid)
        assert conn.encrypted_token is None and conn.status == "disconnected"
        assert db.get(CommentIngestionJob,UUID(job.json()["jobs"][0]["id"])).status == "cancelled"
    assert client.get(f"/ingestion/posts/{pid}/comments").status_code == 404
    # Synthetic row exercises scoped purge; no production or Meta deletion.
    with Session(get_engine()) as db:
        db.add(SocialComment(workspace_id=workspace,connection_id=cid,post_id=pid,
                             provider_comment_id="ci-comment",comment_text="CI only",is_demo=False))
        db.commit()
    complete = url+"/deletion-requests/"+first.json()["id"]+"/complete"
    assert outsider.post(complete,headers=HEADERS,json={"password":PASSWORD,"confirmation":"DELETE LOCAL PAGE DATA"}).status_code == 404
    assert client.post(complete,headers=HEADERS,json={"password":PASSWORD,"confirmation":"wrong"}).status_code == 422
    result = client.post(complete,headers=HEADERS,json={"password":PASSWORD,"confirmation":"DELETE LOCAL PAGE DATA"})
    assert result.status_code == 200, result.text
    assert result.json()["comments_deleted"] == 1
    assert result.json()["backup_erasure_verified"] is False
    assert client.get(url).json()["stored_comments"] == 0
    assert client.post(complete,headers=HEADERS,json={"password":PASSWORD,"confirmation":"DELETE LOCAL PAGE DATA"}).status_code == 200
    client.close()
    outsider.close()


def test_legacy_cookie_is_cleared_and_login_recovers():
    from datetime import datetime, timedelta, timezone
    import jwt
    client, _ = account()
    me = client.get("/auth/me").json()
    settings = get_settings()
    now = datetime.now(timezone.utc)
    # Validly signed legacy cookie without a server-side session identifier.
    old = jwt.encode({"sub": me["id"], "iat": now, "exp": now+timedelta(hours=1),
                      "iss": "safesphere-ai"}, settings.jwt_secret, algorithm="HS256")
    client.cookies.clear()
    client.cookies.set(settings.cookie_name, old, domain="localhost.local", path="/")
    rejected = client.get("/auth/me")
    assert rejected.status_code == 401
    assert "Max-Age=0" in rejected.headers["set-cookie"]
    login = client.post("/auth/login", headers=HEADERS, json={"email":me["email"],"password":PASSWORD})
    assert login.status_code == 200, login.text
    assert client.get("/auth/me").status_code == 200
    client.close()
