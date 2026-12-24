"""Authenticated selected-Page evidence case API; no external action."""
from typing import Annotated
from uuid import UUID
from fastapi import APIRouter,Depends,HTTPException,Query,Request
from pydantic import BaseModel,ConfigDict,Field
from sqlalchemy import text
from sqlalchemy.orm import Session
from .db import get_db
from .config import get_settings
from .facebook import _require_origin
from .incidents_api import scope
from . import evidence

router=APIRouter(prefix="/evidence-cases",tags=["evidence"])
SessionDep=Annotated[Session,Depends(get_db)]
class Selection(BaseModel):
    model_config=ConfigDict(extra="forbid")
    comment_id:UUID
    content_version:int=Field(gt=0,strict=True)
    result_id:UUID
class CreateCase(BaseModel):
    model_config=ConfigDict(extra="forbid")
    request_id:UUID
    group_id:UUID
    expected_version:int=Field(gt=0,strict=True)
    title:str=Field(min_length=1,max_length=160)
    items:list[Selection]=Field(min_length=1,max_length=25)

def enabled():
    if not get_settings().ai_evidence_enabled:
        raise HTTPException(503,"Real evidence disabled")

@router.post("")
def create(payload:CreateCase,request:Request,db:SessionDep):
    enabled();_require_origin(request,get_settings())
    actor,w,c=scope(db,request,manage=True)
    try:
        ident=evidence.create_case(db,w,c,actor,payload.model_dump(mode="json"))
    except ValueError as exc:
        raise HTTPException(409,str(exc)) from None
    return {"id":ident}

@router.get("")
def cases(request:Request,db:SessionDep,after:UUID|None=None,limit:int=Query(25,ge=1,le=25)):
    enabled();_,w,c=scope(db,request)
    rows=db.execute(text("""SELECT id,title,status,revision,created_at FROM evidence_cases
        WHERE workspace_id=:w AND connection_id=:c AND (CAST(:after AS uuid) IS NULL OR id>CAST(:after AS uuid))
        ORDER BY id LIMIT :limit"""),{"w":w,"c":c,"after":after,"limit":limit+1}).mappings().all()
    return {"cases":[dict(r) for r in rows[:limit]],"next_after":rows[limit-1]["id"] if len(rows)>limit else None}

@router.get("/{case_id}")
def detail(case_id:UUID,request:Request,db:SessionDep,after:UUID|None=None,limit:int=Query(25,ge=1,le=25)):
    enabled();actor,w,c=scope(db,request)
    case=evidence.case_row(db,w,c,case_id)
    if not case: raise HTTPException(404,"Case not found")
    items,cursor=evidence.evidence_rows(db,w,c,case_id,after,limit)
    evidence.audit(db,w,actor,"case_read",case_id,count=len(items))
    db.commit()
    return {"case":dict(case),"items":items,"next_after":cursor}


@router.get("/{case_id}/items/{item_id}/media")
def media(case_id:UUID,item_id:UUID,request:Request,db:SessionDep):
    """Serve exact retained snapshot bytes, not the current or temporary CDN rendition."""
    from .evidence_media import media_response
    enabled();actor,w,c=scope(db,request)
    return media_response(db,get_settings(),actor,w,c,case_id,item_id,request)
