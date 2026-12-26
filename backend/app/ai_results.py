"""SS-012 trusted stage result persistence, exact-version reuse and projection.

No inference, provider SDK, pricing, public launch or fake analysis. The caller
must supply the exact prepared input/context fingerprints. SS-013 attaches
actual call metering before provider adapters are allowed to invoke this writer.
"""
from dataclasses import dataclass
from hashlib import sha256
import json
import re
from typing import Literal
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import text
from sqlalchemy.orm import Session
from .processing_queue import _lock_task, settle_task, _authorized
from .models import SocialConnection, Workspace

HASH = re.compile(r"^[0-9a-f]{64}$")


def safe_validation_reason(stage,exc):
    """Return useful validation diagnostics without persisting model input or evidence."""
    errors=getattr(exc,"errors",None)
    if callable(errors):
        try:
            details=[]
            for issue in errors(include_input=False)[:3]:
                location=".".join(str(part) for part in issue.get("loc",())[:4]) or "result"
                message=str(issue.get("msg","invalid"))[:100]
                details.append(f"{location}: {message}")
            if details:
                return f"AI {stage} result rejected: " + "; ".join(details)
        except Exception:
            pass
    if type(exc) is ValueError:
        message=str(exc).strip()
        if message and len(message)<=180:
            return f"AI {stage} result rejected: {message}"
    return f"AI {stage} result failed validation ({type(exc).__name__})"


Label = Literal["safe","uncertain","bullying","harassment","sexual_harassment","threat",
                "hate","body_shaming","intimidation","privacy_exposure","spam_scam","other"]

class StageOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    comment_id: str
    content_version: int = Field(gt=0)
    stage: Literal["text","image","gif","video","fusion"]
    language: Literal["bn","en","banglish","mixed","unknown"]
    primary_label: Label
    labels: list[Label] = Field(max_length=12)
    severity: Literal["none","low","medium","high","critical"]
    explanation: str = Field(min_length=1,max_length=2000)
    coverage: Literal["complete","partial"]
    requires_review: bool

    @model_validator(mode="after")
    def consistency(self):
        UUID(self.comment_id)
        if len(set(self.labels))!=len(self.labels) or self.primary_label not in self.labels:
            raise ValueError("Invalid labels")
        if self.primary_label=="safe" and (self.labels!=["safe"] or self.severity!="none"):
            raise ValueError("Contradictory safe result")
        if self.primary_label!="safe" and "safe" in self.labels:
            raise ValueError("Contradictory labels")
        if (self.coverage=="partial" or self.primary_label=="uncertain" or self.severity in ("high","critical")) and not self.requires_review:
            raise ValueError("Review required for incomplete or serious result")
        if self.coverage=="partial" and self.primary_label=="safe":
            raise ValueError("Incomplete assessment cannot be safe")
        return self

def digest(value):
    return sha256(json.dumps(value,sort_keys=True,separators=(",",":"),ensure_ascii=False,allow_nan=False).encode()).hexdigest()

@dataclass(frozen=True)
class StageIdentity:
    task_id: UUID
    job_id: UUID
    model_revision_id: UUID
    configuration_key: str
    input_hash: str
    context_hash: str
    reuse_key: str
    comment_id: UUID
    content_version: int
    stage: str

def _identity(db,row,input_hash,context_hash,*,completion=False):
    if not HASH.fullmatch(input_hash) or not HASH.fullmatch(context_hash):
        raise ValueError("Exact prepared input and context hashes required")
    config=db.execute(text("""SELECT r.job_id,r.configuration_key,r.profile,r.status,r.budget_approved,
          m.model_revision_id,m.prompt_key,m.policy_key,m.extractor_key,g.enabled,v.content_hash
        FROM analysis_batches b JOIN analysis_runs r ON r.job_id=b.job_id
        JOIN analysis_run_models m ON m.job_id=r.job_id AND m.stage=:pool
        JOIN model_registry g ON g.id=m.model_revision_id AND g.stage=m.stage
        JOIN comment_versions v ON v.comment_id=:comment_id AND v.version=:content_version
          AND v.workspace_id=:workspace_id AND v.connection_id=:connection_id AND v.post_id=:post_id
        JOIN social_comments c ON c.id=v.comment_id AND c.current_version=v.version
        JOIN analysis_run_current cur ON cur.job_id=r.job_id AND cur.comment_id=v.comment_id
          AND cur.content_version=v.version AND cur.owner_batch_id=b.id
        WHERE b.id=:batch_id AND r.workspace_id=:workspace_id AND r.connection_id=:connection_id
          AND r.post_id=:post_id AND c.source_status='available' AND NOT c.is_demo
          AND r.profile='real' AND ((r.status='active' AND r.budget_approved) OR (:completion AND r.status IN ('active','paused'))) AND g.enabled"""),{**row,"completion":completion}).mappings().one_or_none()
    if config is None:
        return None
    key=digest([str(row[k]) for k in ("workspace_id","connection_id","post_id","comment_id","content_version","pool")]
        +[str(config[k]) for k in ("model_revision_id","configuration_key","prompt_key","policy_key","extractor_key","content_hash")]
        +[input_hash,context_hash])
    return StageIdentity(row["id"],config["job_id"],config["model_revision_id"],config["configuration_key"],
                         input_hash,context_hash,key,row["comment_id"],row["content_version"],row["pool"])

def prepare_stage(engine,task_id,owner,*,input_hash,context_hash):
    """Fenced read-only identity; it is not permission to spend money."""
    with Session(engine) as db:
        row=_lock_task(db,task_id,owner)
        if not row or not row["batch_id"]:
            return None
        if row["pool"]=="text":
            from .ai_text import load_text_input
            prepared=load_text_input(db,row,lock=True)
            if prepared is None or (prepared.input_hash,prepared.context_hash)!=(input_hash,context_hash):
                return None
        if row["pool"] in ("image","gif","video"):
            from .ai_media_contract import current_media_context
            if current_media_context(db,row,lock=True)!=context_hash:
                return None
        return _identity(db,row,input_hash,context_hash)

def _params(row,ident):
    return {**row,"model":ident.model_revision_id,"config":ident.configuration_key,
            "input":ident.input_hash,"context":ident.context_hash,"key":ident.reuse_key}

def _existing(db,params):
    return db.execute(text("""SELECT id,outcome,payload FROM ai_stage_results WHERE workspace_id=:workspace_id
        AND connection_id=:connection_id AND post_id=:post_id AND comment_id=:comment_id
        AND content_version=:content_version AND stage=:pool AND reuse_key=:key AND outcome='succeeded'"""),params).mappings().one_or_none()

def _link(db,row,result_id,reused,outcome,cost_event_id=None):
    db.execute(text("""INSERT INTO ai_stage_result_links(task_id,batch_id,workspace_id,connection_id,post_id,comment_id,
        content_version,stage,result_id,reused,cost_event_id) VALUES(:id,:batch_id,:workspace_id,:connection_id,:post_id,:comment_id,
        :content_version,:pool,:result,:reused,:cost)"""),{**row,"result":result_id,"reused":reused,"cost":cost_event_id})
    db.execute(text("""UPDATE analysis_batch_stages SET status=:outcome WHERE batch_id=:batch_id
        AND comment_id=:comment_id AND content_version=:content_version AND stage=:pool"""),
        {**row,"outcome":"reused" if reused and outcome=="succeeded" else outcome})

def commit_result(engine,identity,owner,output,*,cost_event_id,media_prepared=None,escalation=None):
    """Validate and atomically bind a trusted adapter's result to its stage.

    A lost lease, superseded version, changed config or revoked scope fails
    closed. The matching settled usage receipt is required; already incurred cost may
    remain recorded even when the result itself is stale.
    """
    if identity.stage=="fusion":
        raise ValueError("Fusion must use the deterministic component writer")
    if identity.stage=="text":
        from .ai_text import TextStageOutput
        validated=TextStageOutput.model_validate(output)
    elif identity.stage in ("image","gif","video"):
        from .ai_media_contract import MediaStageOutput,validate_media_output
        validated=MediaStageOutput.model_validate(output)
        if media_prepared is None or (media_prepared.input_hash,media_prepared.context_hash)!=(identity.input_hash,identity.context_hash):
            raise ValueError("Prepared media identity required")
        validate_media_output(validated,media_prepared)
    else:
        validated=StageOutput.model_validate(output)
    payload=validated.model_dump(mode="json")
    if escalation is not None:
        if identity.stage!="text":
            raise ValueError("Text escalation only")
        payload["escalation"]=escalation
    if media_prepared is not None:
        if identity.stage not in ("image","gif","video"):
            raise ValueError("Unexpected media manifest")
        payload["media_manifest"]=media_prepared.manifest()
    if (UUID(payload["comment_id"]),payload["content_version"],payload["stage"])!=(identity.comment_id,identity.content_version,identity.stage):
        raise ValueError("Mismatched result identity")
    outcome="succeeded" if payload["coverage"]=="complete" else "partial"
    written=False
    def writer(db,row):
        nonlocal written
        if _identity(db,row,identity.input_hash,identity.context_hash,completion=True)!=identity:
            raise ValueError("Stage identity changed")
        escalation_receipt=None
        if row["pool"]=="text":
            from .ai_text import load_text_input,validate_against_input
            prepared=load_text_input(db,row,lock=True)
            if prepared is None or (prepared.input_hash,prepared.context_hash)!=(identity.input_hash,identity.context_hash):
                raise ValueError("Text context changed; result cannot become current")
            validate_against_input(validated,prepared)
            from .a1_escalation import verify,needed
            if escalation is not None:
                escalation_receipt=verify(db,row,identity,prepared,validated.model_dump(mode="json"),escalation)
            elif needed(validated.model_dump(mode="json")) and db.execute(text(
                "SELECT EXISTS(SELECT 1 FROM analysis_run_text_escalation WHERE job_id=:j)"),
                {"j":identity.job_id}).scalar_one():
                raise ValueError("Pinned escalation requires explicit assessment outcome")
        if row["pool"] in ("image","gif","video"):
            from .ai_media_contract import current_media_context
            if current_media_context(db,row,lock=True,completion=True)!=identity.context_hash:
                raise ValueError("Media source or context changed")
        if not db.execute(text("""SELECT EXISTS(SELECT 1 FROM ai_cost_events e
            JOIN ai_cost_reservations r ON r.id=e.reservation_id
            JOIN ai_price_catalog p ON p.id=r.price_id
            WHERE e.id=:cost AND r.task_id=:id AND r.task_attempt=:attempts
              AND r.lease_owner=:lease_owner AND r.status='settled'
              AND r.stage_reuse_key=:key AND p.model_revision_id=:model)"""),
            {**row,"cost":cost_event_id,"key":identity.reuse_key,"model":identity.model_revision_id}).scalar_one():
            raise ValueError("Matching actual usage receipt required")
        params=_params(row,identity)
        existing=_existing(db,params)
        if existing:
            if existing["payload"]!=payload or existing["outcome"]!=outcome:
                raise ValueError("Conflicting immutable result")
            result_id=existing["id"]
        else:
            result_id=db.execute(text("""INSERT INTO ai_stage_results(workspace_id,connection_id,post_id,comment_id,
                content_version,stage,model_revision_id,configuration_key,input_hash,context_hash,reuse_key,outcome,payload)
                VALUES(:workspace_id,:connection_id,:post_id,:comment_id,:content_version,:pool,:model,:config,
                    :input,:context,:key,:outcome,CAST(:payload AS jsonb)) RETURNING id"""),
                {**params,"outcome":outcome,"payload":json.dumps(payload,ensure_ascii=False,allow_nan=False)}).scalar_one()
        _link(db,row,result_id,False,outcome,cost_event_id)
        if escalation_receipt and escalation_receipt[1]:
            db.execute(text("""INSERT INTO ai_text_escalation_receipts(result_id,task_id,approval_id,primary_event_id,stronger_event_id)
                VALUES(:r,:id,:approval,:primary,:stronger)"""),{**row,"r":result_id,"approval":escalation_receipt[0],
                "primary":cost_event_id,"stronger":escalation_receipt[1]})
        written=True
    settled=settle_task(engine,identity.task_id,owner,success=True,writer=writer)
    return bool(settled and written)

def reuse_result(engine,identity,owner):
    """Only complete, identical contextual results are reusable."""
    if identity.stage=="fusion":
        raise ValueError("Fusion must use the deterministic component writer")
    class CacheMiss(Exception):
        pass
    written=False
    def writer(db,row):
        nonlocal written
        if _identity(db,row,identity.input_hash,identity.context_hash)!=identity:
            raise CacheMiss()
        if row["pool"]=="text":
            from .ai_text import load_text_input
            prepared=load_text_input(db,row,lock=True)
            if prepared is None or (prepared.input_hash,prepared.context_hash)!=(identity.input_hash,identity.context_hash):
                raise CacheMiss()
        if row["pool"] in ("image","gif","video"):
            from .ai_media_contract import current_media_context
            if current_media_context(db,row,lock=True)!=identity.context_hash:
                raise CacheMiss()
        existing=_existing(db,_params(row,identity))
        if existing is None or existing["outcome"]!="succeeded":
            raise CacheMiss()
        if not db.execute(text("""SELECT EXISTS(SELECT 1 FROM ai_stage_result_links l
            JOIN ai_cost_events e ON e.id=l.cost_event_id AND e.task_id=l.task_id
            WHERE l.result_id=:r AND NOT l.reused)"""),{"r":existing["id"]}).scalar_one():
            raise CacheMiss()
        _link(db,row,existing["id"],True,existing["outcome"])
        written=True
    try:
        settled=settle_task(engine,identity.task_id,owner,success=True,writer=writer)
        return bool(settled and written)
    except CacheMiss:
        return False

def current_results(db,workspace,connection,post,job,comment):
    """Scoped current-version read; no synthetic receipts or stale projections."""
    ws=db.get(Workspace,workspace)
    if ws is None or ws.status!="active" or not _authorized(db.get(SocialConnection,connection),workspace):
        return []
    rows=db.execute(text("""SELECT a.id AS result_id,a.stage,a.payload,a.outcome,l.reused,a.model_revision_id,a.created_at,a.input_hash,a.context_hash,cur.content_version,cur.owner_batch_id
        FROM analysis_run_current cur JOIN analysis_runs r ON r.job_id=cur.job_id
        JOIN social_comments c ON c.id=cur.comment_id AND c.current_version=cur.content_version
        JOIN ai_stage_result_links l ON l.batch_id=cur.owner_batch_id AND l.comment_id=cur.comment_id
          AND l.content_version=cur.content_version
        JOIN ai_stage_results a ON a.id=l.result_id
        WHERE cur.job_id=:j AND cur.workspace_id=:w AND cur.connection_id=:c AND cur.post_id=:p
          AND cur.comment_id=:id AND r.profile='real' AND c.source_status='available' AND NOT c.is_demo
        ORDER BY a.stage"""),{"j":job,"w":workspace,"c":connection,"p":post,"id":comment}).mappings().all()
    text_row=next((row for row in rows if row["stage"]=="text"),None)
    stale_text=False
    if text_row:
        from .ai_text import load_text_input
        prepared=load_text_input(db,{"workspace_id":workspace,"connection_id":connection,"post_id":post,
                                     "comment_id":comment,"content_version":text_row["content_version"]})
        stale_text=prepared is None or (prepared.input_hash,prepared.context_hash)!=(text_row["input_hash"],text_row["context_hash"])
    stale_media=set()
    from .ai_media_contract import current_media_context
    for row in rows:
        if row["stage"] in ("image","gif","video"):
            scope={"workspace_id":workspace,"connection_id":connection,"post_id":post,
                "comment_id":comment,"content_version":row["content_version"],
                "batch_id":row["owner_batch_id"],"pool":row["stage"]}
            if current_media_context(db,scope,completion=True)!=row["context_hash"]:
                stale_media.add(row["stage"])
    stale_fusion=False
    fusion=next((r for r in rows if r["stage"]=="fusion"),None)
    if fusion:
        from .ai_fusion import components,fingerprint
        scope={"workspace_id":workspace,"connection_id":connection,"post_id":post,
            "comment_id":comment,"content_version":fusion["content_version"],"batch_id":fusion["owner_batch_id"],"pool":"fusion"}
        try:
            items=components(db,scope)
            stale_fusion=items is None or fingerprint(items)!=fusion["input_hash"] or fusion["input_hash"]!=fusion["context_hash"]
        except ValueError:
            stale_fusion=True
    return [{k:v for k,v in row.items() if k not in ("input_hash","context_hash","content_version","owner_batch_id")}
            for row in rows if row["stage"] not in stale_media
            and not (stale_text and row["stage"]=="text")
            and not ((stale_text or stale_media or stale_fusion) and row["stage"]=="fusion")]
