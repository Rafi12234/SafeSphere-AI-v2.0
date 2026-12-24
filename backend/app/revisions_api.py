"""SS-032 exact report revision endpoints; web authority only."""
from typing import Literal
from uuid import UUID
from fastapi import APIRouter,Depends,HTTPException,Request
from pydantic import BaseModel,ConfigDict,Field
from sqlalchemy import text
from sqlalchemy.orm import Session
from . import revisions,reports_api
from .config import get_settings
from .db import get_db
router=APIRouter(prefix="/evidence-cases/{case_id}/reports/{report_id}/revisions",tags=["revisions"])
class Input(BaseModel):
    model_config=ConfigDict(extra="forbid")
class Start(Input):
    request_id:UUID
    expected_manifest_hash:str=Field(pattern=r"^[0-9a-f]{64}$")
    expected_case_revision:int=Field(gt=0,strict=True)
class Message(Input):
    request_id:UUID
    expected_revision:int=Field(gt=0,strict=True)
    source:Literal["web","telegram","a5"]
    source_ref:UUID|None=None
    body:str|None=Field(default=None,max_length=1200)
class Proposal(Input):
    expected_revision:int=Field(gt=0,strict=True)
    draft:dict
class Submit(Input):
    expected_revision:int=Field(gt=0,strict=True)
    expected_proposal_hash:str=Field(pattern=r"^[0-9a-f]{64}$")
def context(db,request,case):
    s=get_settings()
    if not s.ai_revisions_enabled or not s.ai_evidence_enabled or not s.ai_reports_enabled:raise HTTPException(503,"Revision workflow disabled")
    a,w,c=reports_api.case_scope(db,request,case,True)
    return s,a,w,c
def run(fn,*args,**kw):
    try:return fn(*args,**kw)
    except ValueError:raise HTTPException(409,"Revision, base report or input changed; reload and review") from None
@router.post("")
def start(case_id:UUID,report_id:UUID,payload:Start,request:Request,db:Session=Depends(get_db)):
    _,a,w,c=context(db,request,case_id)
    return {"id":run(revisions.create,db,w,c,a,case_id,report_id,payload.model_dump(mode="json"))}
@router.get("")
def list_threads(case_id:UUID,report_id:UUID,request:Request,db:Session=Depends(get_db)):
    _,a,w,c=context(db,request,case_id);reports_api.report_record(db,w,c,case_id,report_id)
    rows=db.execute(text("""SELECT id,state,revision,created_at FROM report_revision_threads WHERE workspace_id=:w AND connection_id=:c
        AND actor_user_id=:a AND case_id=:case AND base_report_id=:report AND retention_until>now() ORDER BY created_at DESC LIMIT 10"""),
        revisions.p(w,c,a,case_id,report_id)).mappings().all()
    return {"items":[dict(x) for x in rows]}
@router.get("/{ident}")
def detail(case_id:UUID,report_id:UUID,ident:UUID,request:Request,db:Session=Depends(get_db)):
    _,a,w,c=context(db,request,case_id)
    return run(revisions.read,db,w,c,a,case_id,report_id,ident)
@router.post("/{ident}/messages")
def append(case_id:UUID,report_id:UUID,ident:UUID,payload:Message,request:Request,db:Session=Depends(get_db)):
    _,a,w,c=context(db,request,case_id)
    return {"revision":run(revisions.append,db,w,c,a,case_id,report_id,ident,payload.model_dump(mode="json"))}
@router.post("/{ident}/proposal")
def propose(case_id:UUID,report_id:UUID,ident:UUID,payload:Proposal,request:Request,db:Session=Depends(get_db)):
    _,a,w,c=context(db,request,case_id)
    return {"proposal_hash":run(revisions.propose,db,w,c,a,case_id,report_id,ident,payload.model_dump(mode="json"))}
@router.post("/{ident}/submit")
def submit(case_id:UUID,report_id:UUID,ident:UUID,payload:Submit,request:Request,db:Session=Depends(get_db)):
    s,a,w,c=context(db,request,case_id)
    return {"job_id":run(revisions.submit,db,w,c,a,case_id,report_id,ident,payload.model_dump(mode="json"),s)}
