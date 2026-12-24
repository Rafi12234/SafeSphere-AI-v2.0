"""SS-042 signed Page feed notifications; no provider writes or raw payload retention."""
import hashlib
import hmac
import json
import re
from typing import Annotated
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel
from sqlalchemy import select, text
from sqlalchemy.orm import Session
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool
from .config import get_settings
from .db import get_db
from .facebook import _workspace_context, _audit, _require_origin
from .models import SocialConnection, SocialPost, Workspace

router = APIRouter(tags=["meta-webhooks"])
SessionDep = Annotated[Session, Depends(get_db)]
MAX_BODY = 256 * 1024
MAX_CHANGES = 200
ID_RE = re.compile(r"[0-9]{1,32}(?:_[0-9]{1,32})?")
SCOPES = {"pages_manage_metadata","pages_show_list","pages_read_user_content"}

def configured(settings):
    return bool(settings.meta_webhook_enabled and len(settings.meta_webhook_verify_token)>=32
                and settings.facebook_app_secret and not settings.facebook_app_secret.startswith(("YOUR_","REPLACE_")))

def allowed(connection):
    return (connection is not None and connection.provider=="facebook" and not connection.is_demo
            and connection.status=="connected" and bool(connection.encrypted_token)
            and bool((connection.capabilities or {}).get("selected"))
            and SCOPES.issubset(set(connection.granted_scopes or [])))

def valid_id(value):
    return isinstance(value,str) and ID_RE.fullmatch(value) is not None

def verified_signature(secret,body,signature):
    expected="sha256="+hmac.new(secret.encode(),body,hashlib.sha256).hexdigest()
    return isinstance(signature,str) and len(signature)==len(expected) and hmac.compare_digest(expected.encode(),signature.encode())

def normalized_events(payload):
    if not isinstance(payload,dict) or payload.get("object")!="page" or not isinstance(payload.get("entry"),list):
        raise ValueError("Unexpected webhook payload")
    events=[]
    count=0
    for entry in payload["entry"]:
        if not isinstance(entry,dict) or not isinstance(entry.get("changes"),list):
            raise ValueError("Invalid entry")
        page=entry.get("id")
        stamp=entry.get("time")
        for change in entry["changes"]:
            count+=1
            if count>MAX_CHANGES:
                raise ValueError("Too many changes")
            if not isinstance(change,dict) or change.get("field")!="feed":
                continue
            value=change.get("value")
            if not isinstance(value,dict) or value.get("item")!="comment":
                continue
            verb={"add":"add","edit":"edit","edited":"edit","remove":"remove","delete":"remove"}.get(str(value.get("verb")))
            post=value.get("post_id")
            comment=value.get("comment_id")
            if not verb or not valid_id(page) or not valid_id(post) or not valid_id(comment):
                continue
            if not post.startswith(page+"_") or type(stamp) is not int or not 0<=stamp<=4102444800:
                continue
            key=hashlib.sha256(json.dumps([page,stamp,change],sort_keys=True,separators=(",",":"),ensure_ascii=False).encode()).hexdigest()
            events.append(dict(page=page,post=post,comment=comment,verb=verb,stamp=stamp,key=key))
    return events

@router.get("/webhooks/meta",response_class=PlainTextResponse)
def challenge(mode: str = Query(default="",alias="hub.mode"),
              token: str = Query(default="",alias="hub.verify_token"),
              value: str = Query(default="",alias="hub.challenge")):
    settings=get_settings()
    if not configured(settings):
        raise HTTPException(503,"Meta webhook disabled")
    if mode!="subscribe" or len(token)>1024 or not hmac.compare_digest(token.encode(),settings.meta_webhook_verify_token.encode()):
        raise HTTPException(403,"Invalid webhook verification")
    if not value or len(value)>128 or not value.isascii() or not value.isdigit():
        raise HTTPException(400,"Invalid challenge")
    return value

def accept_events(db,events):
    try:
        # Resolve scopes first, then acquire workspace locks in deterministic order.
        matched=[]
        for e in events:
            scopes=db.execute(text("""SELECT s.workspace_id,s.connection_id,s.post_id
                FROM post_webhook_subscriptions s JOIN social_posts p ON p.id=s.post_id
                JOIN social_connections c ON c.id=s.connection_id
                WHERE s.enabled AND NOT p.is_demo AND NOT c.is_demo AND c.provider='facebook'
                  AND c.provider_account_id=:page AND p.provider_post_id=:post
                ORDER BY s.workspace_id,s.post_id LIMIT 101"""),e).mappings().all()
            if len(scopes)>100 or len(matched)+len(scopes)>500:
                raise HTTPException(503,"Webhook fanout exceeds limit")
            matched.extend((dict(s),e) for s in scopes)
        workspaces={}
        for wid in sorted({s["workspace_id"] for s,e in matched}):
            w=db.scalar(select(Workspace).where(Workspace.id==wid).with_for_update())
            workspaces[wid]=w is not None and w.status=="active"
        for scope,e in matched:
            c=db.get(SocialConnection,scope["connection_id"])
            enabled=db.execute(text("SELECT enabled FROM post_webhook_subscriptions WHERE post_id=:post_id"),scope).scalar_one_or_none()
            if not workspaces[scope["workspace_id"]] or not enabled or not allowed(c):
                continue
            db.execute(text("""INSERT INTO webhook_events(workspace_id,connection_id,post_id,event_key,provider_comment_id,verb,provider_time)
                VALUES (:workspace_id,:connection_id,:post_id,:key,:comment,:verb,:stamp)
                ON CONFLICT(connection_id,event_key) DO NOTHING"""),{**scope,**e})
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise HTTPException(503,"Webhook inbox unavailable") from None

@router.post("/webhooks/meta",response_class=PlainTextResponse)
async def receive(request: Request,db: SessionDep):
    settings=get_settings()
    if not configured(settings):
        raise HTTPException(503,"Meta webhook disabled")
    body=bytearray()
    async for chunk in request.stream():
        if len(body)+len(chunk)>MAX_BODY:
            raise HTTPException(413,"Webhook payload too large")
        body.extend(chunk)
    if not verified_signature(settings.facebook_app_secret,body,request.headers.get("x-hub-signature-256")):
        raise HTTPException(403,"Invalid webhook signature")
    try:
        events=normalized_events(json.loads(body))
    except (ValueError,TypeError,UnicodeError,RecursionError):
        raise HTTPException(400,"Invalid webhook payload") from None
    await run_in_threadpool(accept_events,db,events)
    return "EVENT_RECEIVED"

class SubscriptionInput(BaseModel):
    enabled: bool

@router.put("/webhooks/posts/{post_id}/subscription")
def configure_post(post_id: UUID,payload: SubscriptionInput,request: Request,db: SessionDep):
    _require_origin(request,get_settings())
    user,workspace=_workspace_context(request,db,manage=True)
    db.scalar(select(Workspace).where(Workspace.id==workspace).with_for_update())
    post=db.scalar(select(SocialPost).where(SocialPost.id==post_id,SocialPost.workspace_id==workspace,SocialPost.is_demo.is_(False)))
    if post is None:
        raise HTTPException(404,"Post unavailable")
    connection=db.get(SocialConnection,post.connection_id)
    settings=get_settings()
    if payload.enabled and (not configured(settings) or not settings.meta_gateway_enabled or not settings.comment_ingestion_enabled
                            or not allowed(connection)):
        raise HTTPException(409,"Webhook configuration or required Page permissions unavailable")
    db.execute(text("""INSERT INTO post_webhook_subscriptions(post_id,workspace_id,connection_id,enabled)
        VALUES (:p,:w,:c,:enabled) ON CONFLICT(post_id) DO UPDATE SET enabled=excluded.enabled,updated_at=now()"""),
        {"p":post.id,"w":workspace,"c":post.connection_id,"enabled":payload.enabled})
    if not payload.enabled:
        db.execute(text("""UPDATE webhook_events SET status='cancelled',lease_owner=NULL,lease_until=NULL,finished_at=now()
            WHERE post_id=:p AND workspace_id=:w AND status IN ('pending','retry','running')"""),{"p":post.id,"w":workspace})
    _audit(db,workspace,user,"facebook.webhook_local_subscription_changed",post.connection_id)
    db.commit()
    return {"enabled":payload.enabled,"provider_subscription_verified":False}

def _operator_scope(db,workspace,post_id,*,lock=False):
    if lock:
        ws=db.scalar(select(Workspace).where(Workspace.id==workspace).with_for_update())
    else:
        ws=db.get(Workspace,workspace)
    post=db.scalar(select(SocialPost).where(SocialPost.id==post_id,
        SocialPost.workspace_id==workspace,SocialPost.is_demo.is_(False)))
    connection=db.get(SocialConnection,post.connection_id) if post else None
    if (ws is None or ws.status!="active" or post is None or not allowed(connection)
            or connection.workspace_id!=workspace):
        raise HTTPException(404,"Post unavailable")
    return {"w":workspace,"c":connection.id,"p":post.id}


@router.get("/webhooks/posts/{post_id}/events")
def list_events(post_id: UUID,request: Request,db: SessionDep,
                limit: int=Query(default=25,ge=1,le=100)):
    _,workspace=_workspace_context(request,db,manage=True)
    scope=_operator_scope(db,workspace,post_id)
    rows=db.execute(text("""SELECT id,verb,status,attempts,received_at,finished_at,last_error
        FROM webhook_events WHERE workspace_id=:w AND connection_id=:c AND post_id=:p
        ORDER BY received_at DESC,id DESC LIMIT :limit"""),{**scope,"limit":limit}).mappings().all()
    return {"events":[dict(row) for row in rows]}


@router.post("/webhooks/posts/{post_id}/events/{event_id}/replay",status_code=202)
def replay_event(post_id: UUID,event_id: UUID,request: Request,db: SessionDep):
    settings=get_settings()
    _require_origin(request,settings)
    user,workspace=_workspace_context(request,db,manage=True)
    scope=_operator_scope(db,workspace,post_id,lock=True)
    if not (configured(settings) and settings.meta_gateway_enabled and settings.comment_ingestion_enabled):
        raise HTTPException(409,"Webhook processing disabled")
    enabled=db.execute(text("""SELECT enabled FROM post_webhook_subscriptions
        WHERE workspace_id=:w AND connection_id=:c AND post_id=:p"""),scope).scalar_one_or_none()
    if not enabled:
        raise HTTPException(409,"Local webhook subscription disabled")
    params={**scope,"id":event_id}
    row=db.execute(text("""SELECT status FROM webhook_events
        WHERE id=:id AND workspace_id=:w AND connection_id=:c AND post_id=:p FOR UPDATE"""),params).scalar_one_or_none()
    if row is None:
        raise HTTPException(404,"Event unavailable")
    if row not in ("review","failed"):
        raise HTTPException(409,"Only review or failed events can be replayed")
    # Reuse the signed inbox identity; the worker hydrates current Graph state.
    # No raw payload, provider write, forced deletion or bypass of run fences.
    db.execute(text("""UPDATE webhook_events SET status='pending',attempts=0,last_error=NULL,
        available_at=now(),finished_at=NULL,lease_owner=NULL,lease_until=NULL
        WHERE id=:id AND workspace_id=:w AND connection_id=:c AND post_id=:p"""),params)
    _audit(db,workspace,user,"facebook.webhook_event_replay_queued",scope["c"])
    db.commit()
    return {"id":str(event_id),"status":"pending"}
