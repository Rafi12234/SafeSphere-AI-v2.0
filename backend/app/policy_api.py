"""Authenticated bounded public-policy search; no private corpus or legal verdict."""
from datetime import date
from typing import Annotated,Literal
from fastapi import APIRouter,Depends,Request,Query,HTTPException
from sqlalchemy.orm import Session
from .db import get_db
from .facebook import _workspace_context
from .config import get_settings
from .policy_retrieval import search
from .policy_citations import candidate_citations
router=APIRouter(prefix="/policy",tags=["policy"])
SessionDep=Annotated[Session,Depends(get_db)]
@router.get("/search")
def policy_search(request:Request,db:SessionDep,q:str=Query(min_length=1,max_length=300),
    as_of:date=Query(),language:Literal["bn","en"]="bn",limit:int=Query(8,ge=1,le=10)):
    _workspace_context(request,db)
    if not get_settings().ai_policy_enabled: raise HTTPException(503,"Reviewed policy retrieval disabled")
    try:
        found=search(db,q,as_of,language,limit)
        return {"retrieval_mode":found["mode"],**candidate_citations(db,found,as_of,language)}
    except ValueError as exc: raise HTTPException(422,str(exc)) from None
