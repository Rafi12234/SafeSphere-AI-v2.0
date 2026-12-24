"""All author metadata tests use synthetic IDs and mocked Graph."""
import os
from uuid import UUID, uuid4
from datetime import datetime, timezone
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session
import pytest

from app import authors
from app.config import get_settings
from app.db import get_engine
from app.facebook_service import encrypt_page_token, MetaAPIError
from app.main import app
from app.models import SocialAuthor, SocialComment, SocialConnection, SocialPost

@pytest.mark.parametrize("bad", [
    "https://evil.example/profile.php?id=123", "https://www.facebook.com/l.php?u=x",
    "https://www.facebook.com/profile.php?id=1&id=2", "https://www.facebook.com/groups",
    "https://user@facebook.com/example", "javascript:alert(1)",
])
def test_manual_url_rejects_redirects_and_invalid_links(bad):
    with pytest.raises(ValueError):
        authors.normalize_manual_url(bad)

def test_manual_url_preserves_supplied_id_without_guessing():
    assert authors.normalize_manual_url("https://m.facebook.com/profile.php?id=123") == "https://www.facebook.com/profile.php?id=123"

@pytest.mark.skipif(os.getenv("SAFESPHERE_RUN_DB_TESTS") != "1", reason="Disposable PG only")
def test_author_cache_scope_and_manual_provenance(monkeypatch):
    origin = "http://localhost:3000"
    headers = {"Origin": origin}
    def account():
        client = TestClient(app, base_url=origin)
        reg = client.post("/auth/register", headers=headers, json={"email":uuid4().hex+"@example.org",
            "password":"safe-test-password-123456","display_name":"CI account"})
        assert reg.status_code == 201, reg.text
        return client, UUID(reg.json()["workspace_id"])
    client, ws = account()
    outsider, _ = account()
    settings = get_settings().model_copy(update={"facebook_author_enrichment_enabled":True,
        "facebook_app_id":"ci-app","facebook_app_secret":"ci-secret","facebook_config_id":"ci-config",
        "facebook_token_encryption_key":Fernet.generate_key().decode()})
    monkeypatch.setattr(authors,"get_settings",lambda:settings)
    cid,pid,aid = uuid4(),uuid4(),uuid4()
    with Session(get_engine()) as db:
        db.add(SocialConnection(id=cid,workspace_id=ws,provider="facebook",provider_account_id="12345",
            display_name="CI Page",status="connected",capabilities={"selected":True},is_demo=False,
            encrypted_token=encrypt_page_token("ci",settings),granted_scopes=["pages_read_user_content"]))
        db.flush()
        db.add(SocialPost(id=pid,workspace_id=ws,connection_id=cid,provider_post_id="12345_123",is_demo=False))
        db.add(SocialAuthor(id=aid,workspace_id=ws,connection_id=cid,provider_author_id="98765",
                            identity_quality="provider_id",display_name="CI author",is_demo=False))
        db.flush()
        db.add(SocialComment(workspace_id=ws,connection_id=cid,post_id=pid,author_id=aid,provider_comment_id="ci",is_demo=False))
        db.commit()
    url="/authors/"+str(aid)
    calls=[]
    def fake_graph(client_http, settings_used, path, token, *, params, page_id=None):
        calls.append(path)
        assert token=="ci" and path=="98765" and params=={"fields":"id,picture"}
        return {"id":"98765","picture":{"data":{"url":"https://scontent.fbcdn.net/ci.jpg","is_silhouette":False}}}
    monkeypatch.setattr(authors,"graph_get",fake_graph)
    assert outsider.get(url).status_code==404
    assert outsider.post(url+"/refresh",headers=headers).status_code==404
    assert client.get(url).json()["author"]["avatar_url"] is None and not calls
    first=client.post(url+"/refresh",headers=headers)
    assert first.status_code==200,first.text
    assert first.json()["author"]["avatar_url"].endswith("ci.jpg")
    assert client.post(url+"/refresh",headers=headers).json()["cached"] is True
    assert calls==["98765"]
    assert client.put(url+"/manual-profile",headers=headers,json={"url":"https://facebook.com/ci.profile"}).status_code==422
    saved=client.put(url+"/manual-profile",headers=headers,json={"url":"https://facebook.com/ci.profile","attested":True})
    assert saved.status_code==200,saved.text
    assert saved.json()["author"]["manual_profile_provenance"]=="workspace_user_supplied_unverified"
    assert client.put(url+"/manual-profile",headers=headers,json={"url":None}).json()["author"]["manual_profile_url"] is None
    client.close()
    outsider.close()
