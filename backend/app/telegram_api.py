"""Telegram web settings and secret-verified webhook; no approval via chat."""
import json
from uuid import UUID
from fastapi import APIRouter,Depends,HTTPException,Request
from pydantic import BaseModel,ConfigDict,Field
from sqlalchemy import text
from sqlalchemy.orm import Session
from . import telegram
from .config import get_settings
from .db import get_db
from .facebook import _workspace_context
from .posts import _selected_connection
from .processing_queue import _authorized
router=APIRouter(tags=["telegram"])
class Confirm(BaseModel):
    model_config=ConfigDict(extra="forbid")
    pairing_id:UUID
    code:str=Field(pattern=r"^[0-9]{8}$")
    notifications:bool=False
class Preferences(BaseModel):
    model_config=ConfigDict(extra="forbid",strict=True)
    notifications:bool

def enabled():
    s=get_settings()
    if not telegram.configured(s):raise HTTPException(503,"Telegram is not configured")
    return s
@router.get("/telegram/status")
def status(request:Request,db:Session=Depends(get_db)):
    a,w=_workspace_context(request,db);s=get_settings()
    if not telegram.configured(s):return {"configured":False,"linked":False}
    link=telegram.link_for(db,s,w,a)
    pairing=db.execute(text("""SELECT id,state,expires_at FROM telegram_pairings WHERE bot_id=:b AND workspace_id=:w
        AND actor_user_id=:a AND state IN ('pending','claimed') AND expires_at>now() ORDER BY created_at DESC LIMIT 1"""),
        {"b":telegram.bot_id(s),"w":w,"a":a}).mappings().one_or_none()
    deliveries=[]
    if link:
        deliveries=[dict(r) for r in db.execute(text("""SELECT kind,status,created_at FROM telegram_outbox WHERE link_id=:id
            ORDER BY created_at DESC LIMIT 10"""),{"id":link["id"]}).mappings().all()]
    return {"configured":True,"linked":bool(link),"notifications":bool(link and link["notifications"]),
        "pairing":dict(pairing) if pairing else None,"deliveries":deliveries}
@router.post("/telegram/pair")
def pair(request:Request,db:Session=Depends(get_db)):
    s=enabled();a,w=_workspace_context(request,db)
    try:return telegram.create_pair(db,s,w,a)
    except ValueError as exc:raise HTTPException(409,str(exc)) from None
@router.post("/telegram/confirm")
def confirm(payload:Confirm,request:Request,db:Session=Depends(get_db)):
    s=enabled();a,w=_workspace_context(request,db)
    try:ident=telegram.confirm_pair(db,s,w,a,payload.pairing_id,payload.code,payload.notifications)
    except ValueError as exc:raise HTTPException(409,str(exc)) from None
    return {"linked":True,"id":ident}
@router.post("/telegram/unlink")
def unlink(request:Request,db:Session=Depends(get_db)):
    a,w=_workspace_context(request,db);s=get_settings()
    telegram.lock_workspace(db,w)
    # Revoke even when transport is disabled or credentials rotated.
    rows=db.execute(text("""SELECT * FROM telegram_links WHERE workspace_id=:w AND actor_user_id=:a AND revoked_at IS NULL FOR UPDATE"""),{"w":w,"a":a}).mappings().all()
    for row in rows:telegram.revoke(db,row)
    db.execute(text("""UPDATE telegram_pairings SET state='cancelled',token_hash=NULL WHERE workspace_id=:w AND actor_user_id=:a AND state IN ('pending','claimed')"""),{"w":w,"a":a})
    db.commit();return {"linked":False}
@router.post("/telegram/preferences")
def preferences(payload:Preferences,request:Request,db:Session=Depends(get_db)):
    s=enabled();a,w=_workspace_context(request,db);telegram.lock_workspace(db,w)
    link=telegram.link_for(db,s,w,a)
    if not link:raise HTTPException(404,"Telegram binding unavailable")
    db.execute(text("""UPDATE telegram_links SET notifications=:n,notice_cursor=now(),next_notice_at=now() WHERE id=:id"""),{"id":link["id"],"n":payload.notifications})
    db.commit();return {"notifications":payload.notifications}
@router.get("/telegram/feedback")
def feedback(request:Request,db:Session=Depends(get_db)):
    a,w=_workspace_context(request,db);c=_selected_connection(db,w)
    if not _authorized(c,w):return {"items":[]}
    rows=db.execute(text("""SELECT f.id,f.body,f.created_at FROM telegram_feedback f JOIN telegram_links l ON l.id=f.link_id
        WHERE f.workspace_id=:w AND f.actor_user_id=:a AND f.connection_id=:c AND f.retention_until>now()
        AND f.created_at+make_interval(days=>:days)>now() AND l.revoked_at IS NULL ORDER BY f.created_at DESC LIMIT 20"""),
        {"w":w,"a":a,"c":c.id,"days":c.retention_days or 0}).mappings().all()
    return {"items":[dict(r) for r in rows]}
@router.post("/webhooks/telegram")
async def webhook(request:Request,db:Session=Depends(get_db)):
    s=get_settings()
    if not telegram.verified_secret(s,request.headers.get("X-Telegram-Bot-Api-Secret-Token")):raise HTTPException(403,"Webhook unauthorized")
    body=bytearray()
    async for part in request.stream():
        if len(body)+len(part)>65536:raise HTTPException(413,"Webhook body too large")
        body.extend(part)
    try:raw=json.loads(body)
    except (ValueError,UnicodeError):raise HTTPException(400,"Invalid webhook body") from None
    telegram.ingest(db,s,raw)
    return {"ok":True}
