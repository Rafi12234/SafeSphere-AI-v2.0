"""Local authenticated fixed-sample Gemini demo. No arbitrary inputs."""
from typing import Literal
from fastapi import APIRouter,Depends,HTTPException,Request
from pydantic import BaseModel,ConfigDict,StrictBool
from sqlalchemy.orm import Session
from .config import get_settings
from .db import get_db
from .facebook import _workspace_context,_require_origin
from . import gemini_demo_transport as g
router=APIRouter(prefix="/hackathon",tags=["local-synthetic-demo"])
class DemoRequest(BaseModel):
    model_config=ConfigDict(extra="forbid")
    stage:Literal["text","image","gif","video","report","copilot"]
    confirm_unbilled_project:StrictBool

@router.get("/status")
def status(request:Request,db:Session=Depends(get_db)):
    s=get_settings()
    if s.safesphere_profile!="hackathon":raise HTTPException(404,"Local hackathon profile unavailable")
    _workspace_context(request,db,manage=True)
    try:ready=s.gemini_demo_enabled and bool(g.keys(s))
    except g.Blocked:ready=False
    return {"enabled":ready,"synthetic_only":True,"model":s.gemini_model,"real_analysis_available":False,"paid_route_selected":s.ai_real_provider in ("gemini_paid","gemini_free")}

@router.post("/gemini")
def gemini(payload:DemoRequest,request:Request,db:Session=Depends(get_db)):
    s=get_settings()
    if s.safesphere_profile!="hackathon":raise HTTPException(404,"Local hackathon profile unavailable")
    _require_origin(request,s)
    _workspace_context(request,db,manage=True)
    if not payload.confirm_unbilled_project:raise HTTPException(422,"Confirm one unbilled project before running a sample")
    db.close()
    from benchmarks.gemini_demo import execute
    try:return execute(payload.stage,s,confirmed=True)
    except g.Quota:raise HTTPException(429,"Shared Gemini demo limit reached; do not rotate projects or retry immediately") from None
    except g.Blocked:raise HTTPException(503,"Gemini sample unavailable; check key, project quota or earlier dispatch") from None
    except Exception:raise HTTPException(502,"Sample preparation or response validation failed; no automatic retry") from None
