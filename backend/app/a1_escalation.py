"""SS-016 evidence-based escalation to a separately evaluated stronger model.

One extra independently metered attempt only for uncertain/serious results.
Never discard supported harm or invent missing context. Both model outputs and
their actual usage provenance remain reviewable. Mapping is pinned to the run.
"""
from dataclasses import dataclass
import re
from sqlalchemy import text
from sqlalchemy.orm import Session
from . import a1_provider as a1
from .ai_text import TextStageOutput,validate_against_input
from .ai_results import _identity
from .ai_costs import reserve_call,mark_submitted,release_unsubmitted,mark_ambiguous,settle_usage,quantities
from .processing_queue import _lock_task

RANK={"none":0,"low":1,"medium":2,"high":3,"critical":4}

@dataclass(frozen=True)
class EscalationConfig:
    route_id:object
    model_revision_id:object
    approved:a1.ApprovedConfig

def needed(output):
    return bool(output["primary_label"]=="uncertain" or output["severity"] in ("high","critical")
        or output["uncertainty"] in ("medium","high") or output["context_required"])

def choose(primary,stronger):
    # Prefer supported harm to a safe/uncertain alternative, then severity.
    def score(x):
        return (x["primary_label"] not in ("safe","uncertain"),RANK[x["severity"]],
            x["primary_label"]=="uncertain")
    chosen=dict(stronger if score(stronger)>score(primary) else primary)
    chosen["requires_review"]=True
    if primary["coverage"]=="partial" or stronger["coverage"]=="partial":
        chosen["coverage"]="partial"
        if chosen["primary_label"]=="safe":
            chosen.update(primary_label="uncertain",labels=["uncertain"],severity="low",uncertainty="high")
    return chosen

def partial(primary):
    value=dict(primary,coverage="partial",requires_review=True)
    if value["primary_label"]=="safe":
        value.update(primary_label="uncertain",labels=["uncertain"],severity="low",uncertainty="high")
    return value

def route_for_start(db,w,c,primary_model):
    """Current separately evaluated mapping; no default model or rate."""
    row=db.execute(text("""SELECT e.id FROM ai_a1_escalation_approvals e
        JOIN ai_a1_model_approvals a ON a.id=e.primary_approval_id
        JOIN ai_a1_model_approvals s ON s.id=e.stronger_approval_id
        JOIN model_registry g ON g.id=s.model_revision_id
        JOIN ai_price_catalog p ON p.id=s.price_id AND p.model_revision_id=g.id
        JOIN ai_text_transfer_approvals t ON t.workspace_id=:w AND t.connection_id=:c AND t.policy_key=s.policy_key AND t.provider=g.provider
        JOIN workspace_memberships wm ON wm.workspace_id=t.workspace_id AND wm.user_id=t.approved_by
        WHERE a.model_revision_id=:m AND s.model_revision_id<>a.model_revision_id AND g.provider='openai' AND g.stage='text' AND g.enabled
          AND a.prompt_key=:prompt AND s.prompt_key=:prompt AND a.policy_key=:policy AND s.policy_key=:policy
          AND a.extractor_key=:extractor AND s.extractor_key=:extractor
          AND e.approved_at<=now() AND e.expires_at>now() AND e.revoked_at IS NULL
          AND a.approved_at<=now() AND a.expires_at>now() AND a.revoked_at IS NULL
          AND s.approved_at<=now() AND s.expires_at>now() AND s.revoked_at IS NULL
          AND t.approved_at<=now() AND t.expires_at>now() AND t.revoked_at IS NULL AND wm.role='owner' AND wm.status='active'
          AND p.mode='online' AND p.currency='USD' AND p.effective_at<=now() AND p.verified_at<=now()
          AND NOT EXISTS(SELECT 1 FROM ai_price_catalog n WHERE n.model_revision_id=p.model_revision_id
            AND n.mode='online' AND n.effective_at<=now() AND n.verified_at<=now() AND n.effective_at>p.effective_at)
        ORDER BY e.approved_at DESC LIMIT 1 FOR SHARE OF e,a,s,g,p,t,wm"""),
        {"w":w,"c":c,"m":primary_model,"prompt":a1.PROMPT_KEY,"policy":a1.POLICY_KEY,"extractor":a1.EXTRACTOR_KEY}).scalar_one_or_none()
    return row

def approved(db,task,identity,primary):
    if primary is None:
        return None
    row=db.execute(text("""SELECT e.id AS route_id,g.id AS model_revision_id,g.model_id,p.id AS price_id,p.rates,
        s.max_input_tokens,s.max_output_tokens,s.id AS approval_id,t.id AS transfer_id
        FROM analysis_run_text_escalation b JOIN ai_a1_escalation_approvals e ON e.id=b.approval_id
        JOIN ai_a1_model_approvals s ON s.id=e.stronger_approval_id
        JOIN model_registry g ON g.id=s.model_revision_id
        JOIN ai_price_catalog p ON p.id=s.price_id AND p.model_revision_id=g.id
        JOIN ai_text_transfer_approvals t ON t.id=:transfer AND t.workspace_id=:workspace_id AND t.connection_id=:connection_id
          AND t.provider=g.provider AND t.policy_key=s.policy_key
        JOIN workspace_memberships wm ON wm.workspace_id=t.workspace_id AND wm.user_id=t.approved_by
        WHERE b.job_id=:job AND e.primary_approval_id=:primary AND g.id<>:model
          AND g.provider='openai' AND g.stage='text' AND g.enabled
          AND s.prompt_key=:prompt AND s.policy_key=:policy AND s.extractor_key=:extractor
          AND e.approved_at<=now() AND e.expires_at>now() AND e.revoked_at IS NULL
          AND s.approved_at<=now() AND s.expires_at>now() AND s.revoked_at IS NULL
          AND t.approved_at<=now() AND t.expires_at>now() AND t.revoked_at IS NULL AND wm.role='owner' AND wm.status='active'
          AND p.mode='online' AND p.currency='USD' AND p.effective_at<=now() AND p.verified_at<=now()
          AND NOT EXISTS(SELECT 1 FROM ai_price_catalog n WHERE n.model_revision_id=p.model_revision_id
            AND n.mode='online' AND n.effective_at<=now() AND n.verified_at<=now() AND n.effective_at>p.effective_at)
        FOR SHARE OF e,s,g,p,t,wm"""),{**task,"transfer":primary.transfer_id,"primary":primary.approval_id,
        "job":identity.job_id,"model":identity.model_revision_id,"prompt":a1.PROMPT_KEY,"policy":a1.POLICY_KEY,
        "extractor":a1.EXTRACTOR_KEY}).mappings().one_or_none()
    if not row:
        return None
    rates=quantities(row["rates"])
    if set(rates)!={"input_tokens","cached_input_tokens","output_tokens"} or rates["cached_input_tokens"]>rates["input_tokens"]:
        return None
    if not re.fullmatch(r"[A-Za-z0-9._:-]{1,200}",row["model_id"]):
        return None
    return EscalationConfig(row["route_id"],row["model_revision_id"],a1.ApprovedConfig(
        row["model_id"],row["price_id"],row["max_input_tokens"],row["max_output_tokens"],row["approval_id"],row["transfer_id"]))

def maybe_escalate(engine,settings,identity,prepared,owner,output,*,client_factory=None):
    if not needed(output):
        return output,None
    with Session(engine) as db:
        route=db.execute(text("SELECT approval_id FROM analysis_run_text_escalation WHERE job_id=:j"),{"j":identity.job_id}).scalar_one_or_none()
        if route is None:
            return output,None
        row=_lock_task(db,identity.task_id,owner)
        primary=a1._approved(db,row,identity) if row else None
        config=approved(db,row,identity,primary) if row else None
        workspace=row["workspace_id"] if row else None
    def incomplete(status,**extra):
        return partial(output),{"status":status,"route_id":str(route),"primary":output,**extra}
    if not settings.ai_a1_escalation_enabled:
        return incomplete("disabled")
    if not config:
        return incomplete("not_approved")
    stronger=config.approved
    try:
        body=a1.request_body(identity,prepared,stronger)
    except ValueError:
        return incomplete("input_bound")
    def guard(db,row):
        return approved(db,row,identity,a1._approved(db,row,identity))==config
    rid=reserve_call(engine,identity,owner,price_id=stronger.price_id,
        max_units={"input_tokens":stronger.max_input_tokens,"cached_input_tokens":0,"output_tokens":stronger.max_output_tokens},
        call_key="escalation",alternate_model_id=config.model_revision_id,approval_guard=guard)
    if rid is None:
        return incomplete("budget_or_approval_blocked")
    if not mark_submitted(engine,identity,owner,rid,approval_guard=guard):
        release_unsubmitted(engine,workspace,rid)
        return incomplete("budget_or_approval_blocked")
    try:
        raw=a1.send_request(settings,body,rid,client_factory=client_factory)
        request,units=a1.decode_usage(raw,stronger)
        event=settle_usage(engine,workspace,rid,provider_request_id=request,actual_units=units)
        if not event:
            raise ValueError("Escalation usage unavailable")
    except Exception:
        mark_ambiguous(engine,workspace,rid)
        return incomplete("ambiguous",reservation_id=str(rid))
    try:
        secondary=a1.decode_output(raw,identity,prepared)
    except (ValueError,TypeError,KeyError,AttributeError):
        return incomplete("invalid_output",stronger_event_id=str(event))
    return choose(output,secondary),{"status":"completed","route_id":str(route),"primary":output,
        "stronger":secondary,"stronger_event_id":str(event),"model_revision_id":str(config.model_revision_id)}

def verify(db,row,identity,prepared,output,meta):
    """Validate both independent outputs and any additional paid receipt."""
    route=db.execute(text("""SELECT e.id,s.model_revision_id,s.price_id FROM analysis_run_text_escalation b
        JOIN ai_a1_escalation_approvals e ON e.id=b.approval_id
        JOIN ai_a1_model_approvals s ON s.id=e.stronger_approval_id WHERE b.job_id=:j"""),
        {"j":identity.job_id}).mappings().one_or_none()
    if not route or str(route["id"])!=meta.get("route_id"):
        raise ValueError("Escalation route is not pinned to run")
    def validated(value):
        result=validate_against_input(TextStageOutput.model_validate(value),prepared).model_dump(mode="json")
        if result["comment_id"]!=str(identity.comment_id) or result["content_version"]!=identity.content_version:
            raise ValueError("Escalation result identity mismatch")
        return result
    primary=validated(meta["primary"])
    if not needed(primary):
        raise ValueError("Unnecessary escalation")
    status=meta["status"];event=meta.get("stronger_event_id")
    if status in ("completed","invalid_output"):
        if not event or not db.execute(text("""SELECT EXISTS(SELECT 1 FROM ai_cost_events e
            JOIN ai_cost_reservations r ON r.id=e.reservation_id
            WHERE e.id=:event AND r.task_id=:id AND r.task_attempt=:attempts AND r.lease_owner=:lease_owner
              AND r.call_key='escalation' AND r.stage_reuse_key=:key AND r.status='settled' AND r.price_id=:price)"""),
            {**row,"event":event,"key":identity.reuse_key,"price":route["price_id"]}).scalar_one():
            raise ValueError("Actual stronger-model usage receipt required")
    if status=="completed":
        secondary=validated(meta["stronger"])
        if meta.get("model_revision_id")!=str(route["model_revision_id"]) or choose(primary,secondary)!=output:
            raise ValueError("Escalation fusion mismatch")
    elif status in ("disabled","not_approved","input_bound","budget_or_approval_blocked","ambiguous","invalid_output"):
        if partial(primary)!=output:
            raise ValueError("Incomplete escalation cannot claim complete coverage")
        if status=="ambiguous" and not db.execute(text("""SELECT EXISTS(SELECT 1 FROM ai_cost_reservations r
            WHERE r.id=:rid AND r.task_id=:id AND r.task_attempt=:attempts AND r.lease_owner=:lease_owner
              AND r.call_key='escalation' AND r.stage_reuse_key=:key AND r.status IN ('ambiguous','submitted'))"""),
            {**row,"rid":meta.get("reservation_id"),"key":identity.reuse_key}).scalar_one():
            raise ValueError("Missing ambiguous stronger-model reservation")
    else:
        raise ValueError("Unknown escalation state")
    return route["id"],event
