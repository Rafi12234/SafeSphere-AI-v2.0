"""Explicit web-authorized MCP actions. Never exposed to A5 provider or read-only invoke."""
from uuid import UUID
from typing import Literal
from fastapi import APIRouter,Depends,HTTPException,Request
from pydantic import BaseModel,ConfigDict,Field,ValidationError
from sqlalchemy.orm import Session
from sqlalchemy import text
from . import analysis_api,reports_api,mcp_tools,evidence
from .db import get_db
from .incidents_api import scope
from .config import get_settings
from .models import AuditLog
router=APIRouter(prefix="/mcp/actions",tags=["mcp-web-actions"])
class Analysis(analysis_api.StartInput):
    post_id:UUID=Field(strict=False)
class Draft(reports_api.ReportInput):
    case_id:UUID
class CaseProposal(BaseModel):
    model_config=ConfigDict(extra="forbid")
    case_id:UUID
    expected_revision:int=Field(gt=0,strict=True)
    note:str=Field(min_length=1,max_length=1200)
class Action(BaseModel):
    model_config=ConfigDict(extra="forbid",strict=True)
    tool:Literal["request_analysis","create_report_draft","propose_case_update"]
    arguments:dict
    confirmed:Literal[True]
ACTIONS={"request_analysis":Analysis,"create_report_draft":Draft,"propose_case_update":CaseProposal}
@router.get("")
def list_actions(request:Request,db:Session=Depends(get_db)):
    if not get_settings().ai_mcp_enabled:raise HTTPException(503,"MCP disabled")
    scope(db,request,manage=True)
    return {"actions":[{"name":k,"inputSchema":v.model_json_schema(),"requires_explicit_web_confirmation":True} for k,v in ACTIONS.items()]}
@router.post("")
def action(payload:Action,request:Request,db:Session=Depends(get_db)):
    if not get_settings().ai_mcp_enabled:raise HTTPException(503,"MCP disabled")
    actor,w,c=scope(db,request,manage=True)
    try:args=ACTIONS[payload.tool].model_validate(payload.arguments)
    except ValidationError:raise HTTPException(422,"Invalid action arguments") from None
    if payload.tool=="request_analysis":mcp_tools.post_exists(db,mcp_tools.Context(actor,w,c,actor),args.post_id)
    else:
        record=evidence.case_row(db,w,c,args.case_id)
        if not record or record["revision"]!=args.expected_revision or record["status"]=="closed":raise HTTPException(409,"Case changed or unavailable")
    db.add(AuditLog(workspace_id=w,actor_user_id=actor,event_type="mcp.web_action_requested",object_type="social_connection",
        object_id=c,metadata_json={"tool":payload.tool}))
    db.commit()
    if payload.tool=="request_analysis":
        return analysis_api.start(args.post_id,analysis_api.StartInput(cap_usd=args.cap_usd,monitor=args.monitor),request,db)
    if payload.tool=="create_report_draft":
        return reports_api.create(args.case_id,reports_api.ReportInput.model_validate(args.model_dump(exclude={"case_id"})),request,db)
    # Draft proposal only; the revision workflow owns actual immutable changes.
    return {"case_id":args.case_id,"expected_revision":args.expected_revision,"proposed_note":args.note,
        "status":"proposal_only","delivery_authorized":False}
