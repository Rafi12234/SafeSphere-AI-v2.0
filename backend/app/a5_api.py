"""Authenticated A5 API; explicit tool context and per-turn paid opt-in."""
from typing import Literal
from uuid import UUID
from fastapi import APIRouter,Depends,HTTPException,Request
from pydantic import BaseModel,ConfigDict,Field
from sqlalchemy import text
from sqlalchemy.orm import Session
from . import a5_copilot,a5_provider,mcp_tools,a5_routing
from .config import get_settings
from .db import get_db
from .incidents_api import scope
router=APIRouter(prefix="/copilot",tags=["a5"])
class Suggest(BaseModel):
    model_config=ConfigDict(extra="forbid")
    question:str=Field(min_length=1,max_length=1200)
class Turn(BaseModel):
    model_config=ConfigDict(extra="forbid")
    request_id:UUID
    server:mcp_tools.Server
    tool:str=Field(min_length=1,max_length=64)
    arguments:dict
    question:str=Field(min_length=1,max_length=1200)
    mode:Literal["local","ai"]="local"
    max_charge_usd:str=Field(default="0",max_length=26)

def enabled():
    s=get_settings()
    if not s.ai_mcp_enabled or not s.ai_copilot_enabled:raise HTTPException(503,"Copilot disabled")
    return s
@router.get("/availability")
def availability(request:Request,db:Session=Depends(get_db)):
    s=enabled();_,w,c=scope(db,request)
    return {"local":True,"ai":bool(a5_provider.approval(db,w,c,s)),"tools":{k:mcp_tools.catalog(k) for k in mcp_tools.TOOLS}}
@router.post("/suggest")
def suggest(payload:Suggest,request:Request,db:Session=Depends(get_db)):
    enabled();scope(db,request)
    return a5_routing.suggest(payload.question)
@router.get("/turns")
def list_turns(request:Request,db:Session=Depends(get_db)):
    enabled();a,w,c=scope(db,request)
    rows=db.execute(text("""SELECT id,status,mode,server,tool,error_code,created_at FROM a5_turns
        WHERE workspace_id=:w AND connection_id=:c AND actor_user_id=:a AND retention_until>now()
        ORDER BY created_at DESC,id LIMIT 20"""),{"w":w,"c":c,"a":a}).mappings().all()
    return {"items":[dict(r) for r in rows]}
@router.post("/turns",status_code=202)
def create(payload:Turn,request:Request,db:Session=Depends(get_db)):
    s=enabled();a,w,c=scope(db,request)
    try:id=a5_copilot.enqueue(db,s,a,w,c,payload.model_dump(mode="json"))
    except ValueError as exc:raise HTTPException(409,"Invalid turn, active request or approval unavailable") from None
    return {"id":id}
@router.get("/turns/{ident}")
def detail(ident:UUID,request:Request,db:Session=Depends(get_db)):
    enabled();a,w,c=scope(db,request)
    row=db.execute(text("""SELECT * FROM a5_turns WHERE id=:id AND workspace_id=:w AND connection_id=:c AND actor_user_id=:a"""),
        {"id":ident,"w":w,"c":c,"a":a}).mappings().one_or_none()
    if not row:raise HTTPException(404,"Turn unavailable")
    return a5_copilot.result(db,dict(row))
