import os
from datetime import datetime,timezone
from uuid import uuid4
import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from cryptography.fernet import Fernet
from app import telegram,telegram_api
from app.config import get_settings
from app.db import get_engine
from test_ingestion_integration import account,fixture_page,ORIGIN
def event(i,chat_id,body,**extra):
    return {"update_id":i,"message":{"date":int(datetime.now(timezone.utc).timestamp()),"chat":{"type":"private","id":chat_id},"from":{"id":chat_id,"is_bot":False},"text":body,**extra}}
def test_parse_private_only_no_approval():
    assert telegram.parse_update(event(1,100,"/status"))[2]=="status"
    assert telegram.parse_update(event(1,100,"approve report")) is None
    assert telegram.parse_update(event(1,100,"/status",forward_origin={})) is None
    assert telegram.parse_update(event(1,100,"/status",chat={"type":"group","id":100})) is None
@pytest.mark.skipif(os.getenv("SAFESPHERE_RUN_DB_TESTS")!="1",reason="Disposable PostgreSQL required")
def test_verified_pair_replay_feedback_unlink(monkeypatch):
    s=get_settings().model_copy(update={"telegram_enabled":True,"telegram_bot_token":"123456:"+("X"*30),"telegram_webhook_secret":"S"*40,
        "telegram_bot_username":"SafeSphereFixtureBot","facebook_token_encryption_key":Fernet.generate_key().decode()})
    monkeypatch.setattr(telegram_api,"get_settings",lambda:s)
    client,w=account();other,ow=account();c,p=fixture_page(w,s)
    with Session(get_engine()) as db:
        db.execute(text("UPDATE social_connections SET retention_days=7 WHERE id=:id"),{"id":c});db.commit()
    headers={"Origin":ORIGIN};hook={"X-Telegram-Bot-Api-Secret-Token":s.telegram_webhook_secret}
    chat=100000000+(uuid4().int%1000000000);ident=uuid4().int%1000000000
    pair=client.post("/telegram/pair",headers=headers).json()
    token=pair["url"].split("start=")[1]
    update=event(ident,chat,"/start "+token)
    assert client.post("/webhooks/telegram",json=update).status_code==403
    assert client.post("/webhooks/telegram",json=update,headers=hook).status_code==200
    assert client.post("/webhooks/telegram",json=update,headers=hook).status_code==200
    assert telegram.inbox_one(get_engine(),s)
    sent=[]
    def sender(settings,cid,body):sent.append((cid,body));return "sent",1
    assert telegram.outbox_one(get_engine(),s,sender=sender)
    assert len(sent)==1 and sent[0][0]==chat
    assert not client.get("/telegram/status").json()["linked"]
    from uuid import UUID
    code=telegram.code(s,UUID(pair["pairing_id"]),chat)
    confirm={"pairing_id":pair["pairing_id"],"code":code,"notifications":True}
    assert other.post("/telegram/confirm",json=confirm,headers=headers).status_code==409
    assert client.post("/telegram/confirm",json=confirm,headers=headers).status_code==200
    assert client.post("/telegram/confirm",json=confirm,headers=headers).status_code==409
    assert client.get("/telegram/status").json()["linked"]
    feedback=event(ident+1,chat,"/revise Add factual context")
    assert client.post("/webhooks/telegram",json=feedback,headers=hook).status_code==200
    assert telegram.inbox_one(get_engine(),s)
    assert client.get("/telegram/feedback").json()["items"][0]["body"]=="Add factual context"
    assert other.get("/telegram/feedback").json()["items"]==[]
    assert client.post("/telegram/unlink",headers=headers).status_code==200
    assert not client.get("/telegram/status").json()["linked"]
    assert client.get("/telegram/feedback").json()["items"]==[]
    client.close();other.close()
