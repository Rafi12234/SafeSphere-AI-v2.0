"""Owner-only billing review. No payment or final invoice endpoint."""
from datetime import date
from typing import Literal
from uuid import UUID
from fastapi import APIRouter,Depends,HTTPException,Request,Query
from pydantic import BaseModel,ConfigDict,Field,SecretStr
from sqlalchemy import text
from sqlalchemy.orm import Session
from . import billing
from .auth import current_user
from .facebook import _workspace_context
from .security import verify_password
from .config import get_settings
from .db import get_db
router=APIRouter(prefix="/billing",tags=["billing"])
class Change(BaseModel):
    model_config=ConfigDict(extra="forbid")
    request_id:UUID
    password:SecretStr=Field(min_length=1,max_length=256)
class Cap(Change):
    cap_usd:str=Field(max_length=26)
    reason:str=Field(min_length=1,max_length=500)
class Statement(Change):
    start:date
    end:date
    provider:str=Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    statement_direct_usd:str=Field(max_length=26)
    statement_sha256:str=Field(pattern=r"^[0-9a-f]{64}$")
    note:str=Field(min_length=1,max_length=500)
class Adjustment(Change):
    statement_review_id:UUID
    amount_usd:str=Field(max_length=26)
    direction:Literal["credit","debit"]
    reason:str=Field(min_length=1,max_length=500)
def scope(db,request):
    if not get_settings().billing_enabled:raise HTTPException(503,"Billing review disabled")
    a,w=_workspace_context(request,db)
    if not db.execute(text("SELECT EXISTS(SELECT 1 FROM workspace_memberships WHERE workspace_id=:w AND user_id=:a AND role='owner' AND status='active')"),{"w":w,"a":a}).scalar_one():raise HTTPException(403,"Owner required")
    return a,w
def mutate(db,request,payload,fn):
    a,w=scope(db,request);billing.lock_owner(db,w,a)
    from .models import AuditLog
    count=db.execute(text("""SELECT count(*) FROM (SELECT 1 FROM audit_logs WHERE workspace_id=:w AND actor_user_id=:a
      AND event_type='billing.stepup_attempt' AND created_at>now()-interval '15 minutes' LIMIT 5) q"""),{"w":w,"a":a}).scalar_one()
    if count>=5:raise HTTPException(429,"Too many approval attempts")
    hashed=current_user(db,request).password_hash
    db.add(AuditLog(workspace_id=w,actor_user_id=a,event_type="billing.stepup_attempt",object_type="workspace",object_id=w,metadata_json={}))
    db.commit()
    if not verify_password(payload.password.get_secret_value(),hashed):raise HTTPException(403,"Step-up failed")
    db.expire_all()
    if scope(db,request)!=(a,w) or current_user(db,request).password_hash!=hashed:raise HTTPException(409,"Authentication changed")
    try:return {"id":fn(db,w,a,payload.model_dump(exclude={"password"}))}
    except ValueError as exc:raise HTTPException(409,str(exc)) from None
@router.get("/summary")
def summary(request:Request,db:Session=Depends(get_db)):
    _,w=scope(db,request);return billing.summary(db,w)
@router.get("/statement")
def statement(start:date,end:date,request:Request,db:Session=Depends(get_db)):
    _,w=scope(db,request)
    try:return billing.invoice(db,w,start,end)
    except ValueError as exc:raise HTTPException(422,str(exc)) from None
@router.get("/events")
def events(request:Request,db:Session=Depends(get_db),before:UUID|None=None,limit:int=Query(25,ge=1,le=50)):
    _,w=scope(db,request)
    # UUID keyset avoids exposing provider request IDs or raw content.
    rows=db.execute(text("""SELECT id,execution_id,agent,stage,provider,direct_usd::text,markup_usd::text,total_usd::text,created_at
      FROM billing_actual_events WHERE workspace_id=:w AND (CAST(:before AS uuid) IS NULL OR id<:before)
      ORDER BY id DESC LIMIT :limit"""),{"w":w,"before":before,"limit":limit+1}).mappings().all()
    return {"items":[dict(x) for x in rows[:limit]],"next_before":rows[limit-1]["id"] if len(rows)>limit else None}
@router.get("/reviews")
def reviews(request:Request,db:Session=Depends(get_db)):
    _,w=scope(db,request)
    s=db.execute(text("""SELECT id,provider,period_start,period_end,statement_direct_usd::text,recorded_direct_usd::text,
      (statement_direct_usd-recorded_direct_usd)::text AS difference_usd,statement_sha256,created_at
      FROM billing_statement_reviews WHERE workspace_id=:w ORDER BY created_at DESC LIMIT 25"""),{"w":w}).mappings().all()
    a=db.execute(text("""SELECT id,statement_review_id,amount_usd::text,reason,created_at FROM billing_adjustments
      WHERE workspace_id=:w ORDER BY created_at DESC LIMIT 25"""),{"w":w}).mappings().all()
    return {"statements":[dict(x) for x in s],"adjustments":[dict(x) for x in a],"verification":"owner_recorded_not_provider_authenticated"}
@router.post("/cap")
def cap(payload:Cap,request:Request,db:Session=Depends(get_db)):return mutate(db,request,payload,billing.cap)
@router.post("/reviews")
def review(payload:Statement,request:Request,db:Session=Depends(get_db)):return mutate(db,request,payload,billing.statement)
@router.post("/adjustments")
def adjustment(payload:Adjustment,request:Request,db:Session=Depends(get_db)):return mutate(db,request,payload,billing.adjust)
