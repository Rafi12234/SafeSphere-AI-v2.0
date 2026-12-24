"""Conservative local fusion of persisted real modality results, not inference.

No external calls, new provider charge, imagined evidence or cross-tenant
matching. A failed/unavailable/stale component is an explicit coverage gap.
Immutable component IDs and statuses are checked against current scoped inputs
at write and read. A3 may consume the combined result once; components remain
available for detailed review.
"""
import json
from sqlalchemy import text
from .ai_results import StageOutput,digest,_identity,_params,_existing,_link
from .ai_text import load_text_input
from .ai_media_contract import current_media_context
from .processing_queue import settle_task,claim_task

PROVIDER="safesphere_internal"
MODEL_ID="conservative_fusion"
REVISION="v1"
RULES=("union supported non-safe labels; maximum severity; stable severity/stage/label tie break; "
       "any unknown, stale, failed or partial component prevents safe; disagreement requires review")
RULE_KEY=digest([MODEL_ID,REVISION,RULES])
POLICY_KEY=digest("review-not-legal-verdict")
EXTRACTOR_KEY=digest("exact-current-component-receipts-v1")
TERMINAL={"succeeded","reused","partial","failed","unavailable"}
MEDIA={"image","gif","video"}
SEVERITY={"none":0,"low":1,"medium":2,"high":3,"critical":4}

def register_fusion_config(db,job_id):
    """Trusted setup only; internal algorithm revision, not a paid model."""
    params={"provider":PROVIDER,"model":MODEL_ID,"revision":REVISION,"key":RULE_KEY}
    db.execute(text("""INSERT INTO model_registry(provider,model_id,revision,stage,capability_key,
        verification_source,verified_at,enabled) VALUES(:provider,:model,:revision,'fusion',:key,
        'Versioned SafeSphere deterministic fusion rules; no provider inference',now(),true)
        ON CONFLICT(provider,model_id,revision,stage,capability_key) DO NOTHING"""),params)
    model=db.execute(text("""SELECT id FROM model_registry WHERE provider=:provider AND model_id=:model
        AND revision=:revision AND stage='fusion' AND capability_key=:key AND enabled"""),params).scalar_one_or_none()
    if model is None:
        raise ValueError("Internal fusion revision is disabled")
    db.execute(text("""INSERT INTO analysis_run_models(job_id,stage,model_revision_id,prompt_key,policy_key,extractor_key)
        VALUES(:j,'fusion',:m,:key,:policy,:extractor) ON CONFLICT(job_id,stage) DO NOTHING"""),
        {"j":job_id,"m":model,"key":RULE_KEY,"policy":POLICY_KEY,"extractor":EXTRACTOR_KEY})
    if not db.execute(text("""SELECT EXISTS(SELECT 1 FROM analysis_run_models WHERE job_id=:j AND stage='fusion'
        AND model_revision_id=:m AND prompt_key=:key AND policy_key=:policy AND extractor_key=:extractor)"""),
        {"j":job_id,"m":model,"key":RULE_KEY,"policy":POLICY_KEY,"extractor":EXTRACTOR_KEY}).scalar_one():
        raise ValueError("Conflicting run fusion configuration")
    return model

def _configured(db,identity):
    return db.execute(text("""SELECT EXISTS(SELECT 1 FROM analysis_run_models m
        JOIN model_registry g ON g.id=m.model_revision_id AND g.stage=m.stage
        WHERE m.job_id=:j AND m.stage='fusion' AND g.id=:m AND g.enabled
          AND g.provider=:provider AND g.model_id=:model AND g.revision=:revision AND g.capability_key=:key
          AND m.prompt_key=:key AND m.policy_key=:policy AND m.extractor_key=:extractor)"""),
        {"j":identity.job_id,"m":identity.model_revision_id,"provider":PROVIDER,"model":MODEL_ID,
         "revision":REVISION,"key":RULE_KEY,"policy":POLICY_KEY,"extractor":EXTRACTOR_KEY}).scalar_one()

def components(db,task,*,lock=False):
    """Read at most the expected modality stages for one exact member."""
    rows=db.execute(text("""SELECT s.stage,s.status,l.result_id,l.reused,l.cost_event_id,
        a.payload,a.outcome,a.input_hash,a.context_hash
        FROM analysis_batch_stages s
        JOIN analysis_batch_members bm ON bm.batch_id=s.batch_id AND bm.comment_id=s.comment_id
          AND bm.content_version=s.content_version
        LEFT JOIN ai_stage_result_links l ON l.batch_id=s.batch_id AND l.comment_id=s.comment_id
          AND l.content_version=s.content_version AND l.stage=s.stage
          AND l.workspace_id=bm.workspace_id AND l.connection_id=bm.connection_id AND l.post_id=bm.post_id
        LEFT JOIN ai_stage_results a ON a.id=l.result_id AND a.workspace_id=bm.workspace_id
          AND a.connection_id=bm.connection_id AND a.post_id=bm.post_id AND a.comment_id=bm.comment_id
          AND a.content_version=bm.content_version AND a.stage=s.stage
        WHERE s.batch_id=:batch_id AND s.comment_id=:comment_id AND s.content_version=:content_version
          AND bm.workspace_id=:workspace_id AND bm.connection_id=:connection_id AND bm.post_id=:post_id
          AND s.stage<>'fusion' ORDER BY s.stage"""),task).mappings().all()
    if not 2<=len(rows)<=4 or any(r["status"] not in TERMINAL for r in rows):
        return None
    result=[]
    for row in rows:
        stage,status=row["stage"],row["status"]
        item={"stage":stage,"status":status,"result_id":None,"payload":None}
        if status in ("succeeded","reused","partial"):
            # Missing/contradictory paid receipt is not a valid component.
            expected="partial" if status=="partial" else "succeeded"
            if (row["payload"] is None or row["outcome"]!=expected or bool(row["reused"])!=(status=="reused")
                or (not row["reused"] and row["cost_event_id"] is None)):
                raise ValueError("Missing real component result receipt")
            if stage=="text":
                prepared=load_text_input(db,task,lock=lock)
                fresh=prepared is not None and (prepared.input_hash,prepared.context_hash)==(row["input_hash"],row["context_hash"])
            elif stage in MEDIA:
                fresh=current_media_context(db,{**task,"pool":stage},lock=lock,completion=True)==row["context_hash"]
            else:
                fresh=False
            if fresh:
                item["result_id"]=str(row["result_id"])
                item["payload"]=row["payload"]
            else:
                item["status"]="stale"
        result.append(item)
    return result

def fingerprint(items):
    return digest([RULE_KEY,[(item["stage"],item["status"],item["result_id"]) for item in items]])

def combine(comment,version,items):
    if not items or len({x["stage"] for x in items})!=len(items):
        raise ValueError("Invalid component set")
    partial=any(x["status"] not in ("succeeded","reused") for x in items)
    valid=[x for x in items if x["payload"] is not None]
    labels=set()
    severity="none"
    langs=set()
    review=partial
    harmful=[]
    for x in valid:
        p=x["payload"]
        langs.add(p["language"])
        labels.update(label for label in p["labels"] if label!="safe")
        if SEVERITY[p["severity"]]>SEVERITY[severity]:
            severity=p["severity"]
        review=review or p["requires_review"]
        if p["primary_label"] not in ("safe","uncertain"):
            harmful.append((SEVERITY[p["severity"]],x["stage"],p["primary_label"]))
    if harmful:
        primary=sorted(harmful,key=lambda v:(-v[0],v[1],v[2]))[0][2]
    elif partial or labels:
        primary="uncertain"
        labels.add("uncertain")
        severity=severity if severity!="none" else "low"
    else:
        primary="safe"
        severity="none"
        labels={"safe"}
    if partial:
        labels.discard("safe")
        labels.add("uncertain")
    if len({x["payload"]["primary_label"] for x in valid})>1:
        review=True
    if primary=="uncertain":
        review=True
    # Stable output ordering; no concatenation of potentially hostile source text.
    language=next(iter(langs)) if len(langs)==1 else "mixed" if langs-{"unknown"} else "unknown"
    payload=StageOutput(comment_id=str(comment),content_version=version,stage="fusion",language=language,
        primary_label=primary,labels=[primary]+sorted(labels-{primary}),severity=severity,
        explanation="Deterministic combination of available modality assessments; not a new model inference.",
        coverage="partial" if partial else "complete",requires_review=review).model_dump(mode="json")
    payload["derivation_kind"]="deterministic_fusion"
    payload["rule_key"]=RULE_KEY
    payload["components"]=[{k:x[k] for k in ("stage","status","result_id")} for x in items]
    return payload

def execute_claimed_fusion(engine,task_id,owner):
    written=False
    def writer(db,row):
        nonlocal written
        if row["pool"]!="fusion":
            raise ValueError("Fusion task required")
        items=components(db,row,lock=True)
        if items is None:
            raise ValueError("Fusion components not terminal")
        key=fingerprint(items)
        identity=_identity(db,row,key,key)
        if identity is None or not _configured(db,identity):
            raise ValueError("Approved internal rule configuration required")
        payload=combine(row["comment_id"],row["content_version"],items)
        outcome="partial" if payload["coverage"]=="partial" else "succeeded"
        params=_params(row,identity)
        existing=_existing(db,params)
        reused=bool(existing and outcome=="succeeded")
        if reused:
            if existing["payload"]!=payload:
                raise ValueError("Conflicting fusion receipt")
            result_id=existing["id"]
        else:
            result_id=db.execute(text("""INSERT INTO ai_stage_results(workspace_id,connection_id,post_id,comment_id,
                content_version,stage,model_revision_id,configuration_key,input_hash,context_hash,reuse_key,outcome,payload)
                VALUES(:workspace_id,:connection_id,:post_id,:comment_id,:content_version,:pool,:model,:config,
                    :input,:context,:key,:outcome,CAST(:payload AS jsonb)) RETURNING id"""),
                {**params,"outcome":outcome,"payload":json.dumps(payload,ensure_ascii=False)}).scalar_one()
        # No monetary event: this is an explicitly versioned local rule, not
        # a fresh paid model result. The existing batch receipt is atomic.
        _link(db,row,result_id,reused,outcome)
        written=True
    try:
        settled=settle_task(engine,task_id,owner,success=True,writer=writer)
    except ValueError:
        return "blocked"
    return "completed" if settled and written else "stale"

def process_one_fusion(engine,workspace,job):
    task=claim_task(engine,"fusion",workspace_id=workspace,job_id=job,real_only=True)
    if task is None:
        return "idle"
    outcome=execute_claimed_fusion(engine,task["id"],task["lease_owner"])
    if outcome=="blocked":
        from .a1_worker import _defer_unspent
        _defer_unspent(engine,task)
    else:
        from .run_orchestrator import reconcile_run
        reconcile_run(engine,job)
    return outcome
