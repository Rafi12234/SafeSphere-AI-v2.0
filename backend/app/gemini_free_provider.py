"""Local-only unpaid Gemini real-content trial; not production model approval.

The owner explicitly reviews the already-stored controlled content, including
media, before creating an immutable version list. No new comments are fetched
or transferred by this run. Metadata minimization is not automatic anonymity.
"""
import json,re,copy
from datetime import datetime,timezone
from sqlalchemy import text
from sqlalchemy.orm import Session
import httpx
from . import gemini_demo_transport as g
from .provider_projection import project

PROVIDER="gemini_free"
Blocked = g.Blocked
PII=re.compile(r"https?://|www\.|[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}|(?<!\d)(?:\+?\d[\d .()-]{7,}\d)(?!\d)",re.I)


def project_keyring(s):
    """Expose the validated key-to-project mapping for diagnostics and tests."""
    return g.project_keyring(s)


def text_only(s):
    return (getattr(s, "safesphere_profile", None) == "hackathon"
            and getattr(s, "ai_real_provider", None) == PROVIDER
            and getattr(s, "gemini_free_text_only", False))


def enabled(s):
    try:
        return bool(s.safesphere_profile=="hackathon" and s.ai_real_provider==PROVIDER and s.gemini_free_real_content_enabled
            and (not text_only(s) or (s.gemini_free_project_confirmed and s.ai_a1_data_transfer_approved))
            and not s.gemini_demo_enabled and g.project_keyring(s) and g.MODEL.fullmatch(s.gemini_model)
            and g.MODEL.fullmatch(s.gemini_expected_model_version) and not s.ai_a1_escalation_enabled
            and s.ai_a1_microbatch_size==1 and not s.ai_a1_async_batch_size and not s.ai_a1_async_batch_transfer_approved)
    except (ValueError,AttributeError):return False

def registry_key(s,stage):
    from .ai_results import digest
    contract = "local-unpaid-selected-text-v1" if text_only(s) else "local-unpaid-reviewed-stored-content-v1"
    return digest([contract,s.gemini_model,s.gemini_expected_model_version,stage])

def register_models(db,s):
    if not enabled(s):raise ValueError("Local free trial unavailable")
    models={}
    for stage in (("text",) if text_only(s) else ("text","image","gif","video")):
        p={"model":s.gemini_model,"revision":s.gemini_expected_model_version,"stage":stage,"key":registry_key(s,stage)}
        db.execute(text("""INSERT INTO model_registry(provider,model_id,revision,stage,capability_key,verification_source,verified_at,enabled)
            VALUES('gemini_free',:model,:revision,:stage,:key,'Operator-enabled local trial; not evaluated for production',now(),true)
            ON CONFLICT(provider,model_id,revision,stage,capability_key) DO NOTHING"""),p)
        ident=db.execute(text("""SELECT id FROM model_registry WHERE provider='gemini_free' AND model_id=:model
            AND revision=:revision AND stage=:stage AND capability_key=:key AND enabled"""),p).scalar_one_or_none()
        if not ident:raise ValueError("Trial model disabled")
        if not db.execute(text("SELECT EXISTS(SELECT 1 FROM ai_price_catalog WHERE model_revision_id=:m AND mode='online')"),{"m":ident}).scalar_one():
            db.execute(text("""INSERT INTO ai_price_catalog(model_revision_id,mode,currency,rates,markup_eligible,source,effective_at,verified_at)
                VALUES(:m,'online','USD','{"input_tokens":"0","cached_input_tokens":"0","output_tokens":"0"}',false,
                'Operator-confirmed unpaid local trial; no billing guarantee',now(),now())"""),{"m":ident})
        models[stage]=ident
    return models

def model_config(db,s,stage,model):
    if not enabled(s) or (text_only(s) and stage != "text"):return None
    row=db.execute(text("""SELECT g.model_id,g.revision,p.id AS price_id,p.rates,p.markup_eligible
        FROM model_registry g JOIN ai_price_catalog p ON p.model_revision_id=g.id AND p.mode='online'
        WHERE g.id=:m AND g.provider='gemini_free' AND g.enabled AND g.stage=:stage
        AND g.model_id=:model AND g.revision=:revision AND g.capability_key=:key
        AND p.effective_at<=now() AND p.verified_at<=now()
        ORDER BY p.effective_at DESC LIMIT 1"""),{"m":model,"stage":stage,"model":s.gemini_model,
        "revision":s.gemini_expected_model_version,"key":registry_key(s,stage)}).mappings().one_or_none()
    from .ai_costs import quantities
    if not row or row["markup_eligible"]:return None
    rates=quantities(row["rates"])
    return row if set(rates)=={"input_tokens","cached_input_tokens","output_tokens"} and all(v==0 for v in rates.values()) else None

def snapshot(db,job,actor,selection=None):
    db.execute(text("INSERT INTO gemini_free_run_consents(job_id,actor_user_id) VALUES(:j,:a)"),{"j":job.id,"a":actor})
    if selection is not None:
        # Pin the exact displayed rows, never all content fetched for this post.
        # A stale, foreign or mixed selection rolls back the entire launch.
        if not 1 <= len(selection) <= 20:
            raise ValueError("Select 1–20 reviewed text comments")
        for ident, version in selection:
            row = db.execute(text("""SELECT v.snapshot, c.author_display_name, c.comment_text
                FROM social_comments c JOIN comment_versions v ON v.comment_id=c.id
                  AND v.workspace_id=c.workspace_id AND v.connection_id=c.connection_id
                  AND v.post_id=c.post_id AND v.version=c.current_version
                JOIN social_connections sc ON sc.id=c.connection_id AND sc.workspace_id=c.workspace_id
                WHERE c.workspace_id=:w AND c.connection_id=:c AND c.post_id=:p
                  AND c.id=:id AND c.current_version=:v AND c.content_type='text'
                  AND c.source_status='available' AND NOT c.is_demo
                  AND v.observed_at+make_interval(days=>sc.retention_days)>now()
                FOR SHARE OF c"""), {"w":job.workspace_id,"c":job.connection_id,"p":job.post_id,
                                      "id":ident,"v":version}).mappings().one_or_none()
            if not row or row["snapshot"].get("attachment") is not None:
                raise ValueError("Text selection changed or unavailable. Reload and review again.")
            content = row["snapshot"].get("text") or ""
            name = (row["author_display_name"] or "").strip().casefold()
            if content != row["comment_text"] or not content.strip() or PII.search(content) or (len(name)>=3 and name in content.casefold()):
                raise ValueError("Deselect empty comments or comments with possible identifiers.")
            db.execute(text("""INSERT INTO gemini_free_run_inputs
                (job_id,comment_id,content_version,workspace_id,connection_id,post_id)
                VALUES(:j,:id,:v,:w,:c,:p)"""), {"j":job.id,"id":ident,"v":version,
                    "w":job.workspace_id,"c":job.connection_id,"p":job.post_id})
        return
    n=db.execute(text("""INSERT INTO gemini_free_run_inputs(job_id,comment_id,content_version,workspace_id,connection_id,post_id,media_sha256)
        SELECT :j,c.id,c.current_version,c.workspace_id,c.connection_id,c.post_id,
        (SELECT m.sha256_hex FROM comment_media m JOIN media_assets a ON a.id=m.asset_id AND a.workspace_id=m.workspace_id AND a.connection_id=m.connection_id
         WHERE m.comment_id=c.id AND m.content_version=c.current_version AND m.workspace_id=c.workspace_id AND m.connection_id=c.connection_id
           AND m.post_id=c.post_id AND NOT m.is_demo AND m.capture_status='ready' AND a.status='ready' AND m.retention_until>now()
           AND m.sha256_hex=a.sha256_hex LIMIT 1)
        FROM social_comments c JOIN comment_versions v ON v.comment_id=c.id AND v.version=c.current_version
          AND v.workspace_id=c.workspace_id AND v.connection_id=c.connection_id AND v.post_id=c.post_id
        JOIN social_connections sc ON sc.id=c.connection_id AND sc.workspace_id=c.workspace_id
        WHERE c.workspace_id=:w AND c.connection_id=:c AND c.post_id=:p AND NOT c.is_demo AND c.source_status='available'
          AND v.observed_at+make_interval(days=>sc.retention_days)>now()"""),{"j":job.id,"w":job.workspace_id,"c":job.connection_id,"p":job.post_id}).rowcount
    if not n:raise ValueError("Fetch and retain comments before starting the free trial")

def approval(db,task,identity,s):
    if not enabled(s):return None
    valid=db.execute(text("""SELECT EXISTS(SELECT 1 FROM gemini_free_run_consents x
        JOIN analysis_runs r ON r.job_id=x.job_id JOIN analysis_batches b ON b.job_id=r.job_id
        JOIN workspace_memberships wm ON wm.workspace_id=r.workspace_id AND wm.user_id=x.actor_user_id
        JOIN gemini_free_run_inputs i ON i.job_id=r.job_id AND i.comment_id=:comment_id AND i.content_version=:content_version
        WHERE r.job_id=:j AND b.id=:batch_id AND r.workspace_id=:workspace_id AND r.connection_id=:connection_id
        AND r.post_id=:post_id AND r.status='active' AND r.budget_approved AND b.status='open'
        AND wm.role='owner' AND wm.status='active')"""),{**task,"j":identity.job_id}).scalar_one()
    return model_config(db,s,task["pool"],identity.model_revision_id) if valid else None

def eligible(engine,identity,content,sha=None):
    # Obvious identifiers are withheld, not rewritten (exact evidence offsets).
    # The owner's review is still necessary; this is not a complete PII detector.
    if PII.search(content):return False
    with Session(engine) as db:
        row=db.execute(text("""SELECT i.media_sha256,c.author_display_name FROM gemini_free_run_inputs i
            JOIN social_comments c ON c.id=i.comment_id AND c.current_version=i.content_version
            JOIN comment_versions v ON v.comment_id=i.comment_id AND v.version=i.content_version
            JOIN social_connections sc ON sc.id=i.connection_id AND sc.workspace_id=i.workspace_id
            WHERE i.job_id=:j AND i.comment_id=:id AND i.content_version=:v AND c.source_status='available'
              AND v.observed_at+make_interval(days=>sc.retention_days)>now()"""),
            {"j":identity.job_id,"id":identity.comment_id,"v":identity.content_version}).mappings().one_or_none()
    if not row or (sha is not None and row["media_sha256"]!=sha):return False
    name=(row["author_display_name"] or "").strip().casefold()
    return not (len(name)>=3 and name in content.casefold())

def stored_page(engine,workspace,job_id):
    from .run_state import lock_run
    from .batch_boundary import open_batch
    from .comment_versions import sync_state
    from .models import Workspace,SocialConnection
    from .processing_queue import _authorized
    with Session(engine) as db:
        job,run=lock_run(db,job_id)
        if not job or job.workspace_id!=workspace or not run or run["status"]!="active" or not run["budget_approved"] or job.status not in ("pending","retry"):return "idle"
        ws=db.get(Workspace,workspace);conn=db.get(SocialConnection,job.connection_id)
        if not ws or ws.status!="active" or not _authorized(conn,workspace) or not conn.retention_days:return "blocked"
        rows=db.execute(text("""SELECT i.comment_id,i.content_version,i.media_sha256,v.snapshot
            FROM gemini_free_run_inputs i JOIN comment_versions v ON v.comment_id=i.comment_id AND v.version=i.content_version
              AND v.workspace_id=i.workspace_id AND v.connection_id=i.connection_id AND v.post_id=i.post_id
            WHERE i.job_id=:j AND NOT EXISTS(SELECT 1 FROM analysis_run_current r WHERE r.job_id=i.job_id AND r.comment_id=i.comment_id)
            ORDER BY i.comment_id LIMIT 101"""),{"j":job_id}).mappings().all()
        # No external fetch. Missing saved media is an explicit coverage gap.
        members=[]
        for row in rows[:100]:
            snap=copy.deepcopy(row["snapshot"])
            if snap.get("attachment") and not row["media_sha256"]:
                snap["attachment"]={"media_type":"unknown"}
            members.append((row["comment_id"],row["content_version"],snap))
        now=datetime.now(timezone.utc)
        job.status="running";job.pages_fetched+=1;job.comments_fetched+=len(members)
        # Stored versions are observations, not new Facebook captures or edits.
        if job.comments_unchanged is not None:job.comments_unchanged+=len(members)
        job.retry_count=0;job.last_error=None
        job.next_cursor=str(members[-1][0]) if len(rows)>100 else None
        open_batch(db,job,members,now);job.updated_at=now
        sync_state(db,job,now);db.commit()
        return "fetched"

def project_content(body):
    b,restore=project(body)
    content=b["input"][1]["content"]
    data=json.loads(content if isinstance(content,str) else content[0]["text"])
    ctx=data if isinstance(content,str) else data["context"]
    if PII.search(ctx.get("text","")):raise ValueError("Possible personal identifiers in comment")
    # Only comment text, frame bytes, sampling metadata and opaque correlation.
    ctx["post_caption"]="";ctx["parent_text"]="";ctx["parent_missing"]=True
    ctx["context_truncated"]=True
    if isinstance(content,list):
        data["manifest"].pop("ocr",None);data["manifest"].pop("transcript",None)
        data["partial_input"]=True
    raw=json.dumps(data,ensure_ascii=False,separators=(",",":"))
    if isinstance(content,str):b["input"][1]["content"]=raw
    else:content[0]["text"]=raw
    if isinstance(content,list):
        b["input"][0]["content"]+=(
            " Only the comment content and bounded visual frames are supplied; surrounding context and "
            "some derived signals are intentionally withheld. Always return partial coverage and require "
            "human review. Never claim complete coverage for this media assessment."
        )
    else:
        b["input"][0]["content"]+=" Only the comment content is supplied; context outside it is withheld. If context is needed, use partial coverage and require human review."
    return b,restore


def restore_result(value,restore,*,media_input):
    """Restore local correlation IDs and enforce conservative partial-input decisions."""
    value=restore(value)
    if not isinstance(value,dict):
        return value
    value=copy.deepcopy(value)
    context_required=value.get("context_required") is True
    high_uncertainty=value.get("uncertainty")=="high"
    if media_input or context_required:
        # Gemini receives only bounded visual frames / minimized comment context.
        # Do not let an incomplete input become a complete-coverage assessment.
        value["coverage"]="partial"
    if value.get("coverage")=="partial" or high_uncertainty:
        value["requires_review"]=True
    if (value.get("coverage")=="partial" or high_uncertainty) and value.get("primary_label")=="safe":
        # StageOutput intentionally forbids "safe" when coverage is partial.
        # Preserve the result as an uncertain finding instead of discarding it.
        value["primary_label"]="uncertain"
        value["labels"]=["uncertain"]
        value["severity"]="none"
        value["explanation"]=(
            "The supplied input is incomplete or uncertain, so overall safety cannot be established. "
            "Human review is required."
        )
        value["uncertainty"]="high"
        value["requires_review"]=True
    return value

class Rejected(ValueError):
    """A confirmed provider rejection; safe to retry only when delay is positive."""
    def __init__(self, status, retry_after=None, invalid_key=False, error_body=None, reason=None):
        from email.utils import parsedate_to_datetime
        import math

        error = error_body.get("error", {}) if isinstance(error_body, dict) else {}
        details = error.get("details", []) if isinstance(error, dict) else []
        reasons = {item.get("reason") for item in details if isinstance(item, dict) and isinstance(item.get("reason"), str)}
        quota = (status == 429 or (isinstance(error, dict) and error.get("status") == "RESOURCE_EXHAUSTED")
                 or bool(reasons & {"RATE_LIMIT_EXCEEDED", "QUOTA_EXCEEDED", "RESOURCE_EXHAUSTED"}))
        self.delay = 0
        self.retryable = quota
        self.disable_project = False
        if quota:
            seconds = None
            if retry_after:
                try:
                    seconds = float(retry_after)
                    if not math.isfinite(seconds):
                        seconds = None
                except (TypeError, ValueError):
                    try:
                        seconds = (parsedate_to_datetime(retry_after)-datetime.now(timezone.utc)).total_seconds()
                    except (TypeError, ValueError, OverflowError):
                        seconds = None
            if seconds is None:
                for item in details:
                    if isinstance(item, dict) and str(item.get("@type", "")).endswith("RetryInfo"):
                        value = item.get("retryDelay", "")
                        match = re.fullmatch(r"(\d+(?:\.\d+)?)s", str(value))
                        if match:
                            seconds = float(match.group(1))
                            break
            self.delay = max(1, min(86400, math.ceil(seconds if seconds is not None else 60)))
            self.reason = reason or "Gemini project quota reached"
        elif status in (401, 403) or invalid_key:
            self.disable_project = True
            self.reason = reason or "Gemini key or project access rejected"
        elif status == 404:
            self.reason = reason or "Gemini model unavailable"
        else:
            self.reason = reason or "Gemini request or schema rejected"
        super().__init__(self.reason)


def record_rejection(engine, task_id, owner, reservation, rejection):
    from .processing_queue import settle_task

    def release(db, task):
        # Preserve the submission audit trail; rejected zero-cost calls are not charged.
        changed = db.execute(text("""UPDATE ai_cost_reservations r SET status='released',finished_at=now()
            FROM ai_price_catalog p JOIN model_registry m ON m.id=p.model_revision_id
            WHERE r.price_id=p.id AND m.provider='gemini_free' AND r.reserved_usd=0
              AND r.status='submitted' AND r.id=:rid AND r.workspace_id=:workspace_id
              AND r.task_id=:id AND r.lease_owner=:lease_owner AND r.task_attempt=:attempts"""),
            {**task,"rid":reservation}).rowcount
        if changed != 1:
            raise ValueError("Rejection does not match dispatch")
    settled = settle_task(engine, task_id, owner, success=False, retryable=bool(rejection.delay),
                          failure_writer=release, retry_after=rejection.delay, reason=rejection.reason)
    return "rejected" if settled else "ambiguous"


def run(engine,s,body,approval,reservation_id,*,client_factory=None):
    if not enabled(s) or approval.provider!=PROVIDER or body["model"]!=s.gemini_model or approval.revision!=s.gemini_expected_model_version:
        raise ValueError("Local free trial disabled")
    if text_only(s) and not isinstance(body["input"][1]["content"], str):
        raise ValueError("Media unavailable in text-only mode")
    projected,restore=project_content(body)
    if text_only(s):
        projected["input"][0]["content"] += (
            " Return the exact comment_id and content_version. For each harmful label, include "
            "verbatim evidence from text with zero-based Unicode code point offsets, end exclusive. "
            "Include primary_label in labels. Safe requires only the safe label and severity none. "
            "For high/critical severity, uncertainty high, uncertain or partial, set requires_review true."
        )
    payload=g.request(projected)
    from . import gemini_project_scheduler as project_scheduler
    factory=client_factory or (lambda:httpx.Client(timeout=httpx.Timeout(120,connect=5),follow_redirects=False,trust_env=False))
    project_count=len(project_scheduler.keyring(s))
    attempted=set()
    last_rejection=None

    # A confirmed quota/auth rejection belongs to one project, not the whole
    # keyring. Cool or disable that project, then immediately try another one.
    # Ambiguous transport/5xx outcomes never fail over because Gemini may have
    # processed the request already.
    while len(attempted)<project_count:
        claimed=project_scheduler.claim_project(engine,s,reservation_id,tuple(attempted))
        if claimed is None:
            break
        project_id,api_key=claimed
        if project_id in attempted:
            break
        attempted.add(project_id)
        response_received=False
        project_released=False
        try:
            with factory() as client:
                with client.stream("POST",g.ROOT+s.gemini_model+":generateContent",json=payload,
                    headers={"x-goog-api-key":api_key}) as response:
                    status=response.status_code
                    retry_after=response.headers.get("Retry-After")
                    buf=bytearray()
                    for chunk in response.iter_bytes():
                        if len(buf)+len(chunk)>g.MAX_RESPONSE:
                            raise ValueError("Gemini response too large")
                        buf.extend(chunk)
            response_received=True
            if status != 200:
                if status >= 500 or status in (408,425):
                    project_scheduler.release_project(engine,project_id,reservation_id)
                    project_released=True
                    raise ValueError("Gemini response was not confirmed")
                try:
                    error_body=json.loads(buf,object_pairs_hook=g.unique) if buf else {}
                except (ValueError,TypeError):
                    error_body={}
                rejection=Rejected(status,retry_after,g.explicitly_invalid_key(error_body),error_body)
                if rejection.retryable:
                    project_scheduler.cool_project(engine,project_id,reservation_id,rejection.delay)
                elif rejection.disable_project:
                    project_scheduler.disable_project(engine,project_id,reservation_id,rejection.reason)
                else:
                    project_scheduler.release_project(engine,project_id,reservation_id)
                project_released=True
                if rejection.retryable or rejection.disable_project:
                    last_rejection=rejection
                    continue
                raise rejection

            # Free the project as soon as its HTTP request finishes. Parsing and
            # result persistence do not occupy the API key's in-flight slot.
            project_scheduler.release_project(engine,project_id,reservation_id)
            project_released=True
            ident,usage,value=g.decode(json.loads(buf,object_pairs_hook=g.unique),approval.revision)
            units={"input_tokens":usage["input_tokens"],"cached_input_tokens":usage["cached_input_tokens"],
                   "output_tokens":usage["output_tokens"]+usage["reasoning_tokens"]}
            if units["input_tokens"]+units["cached_input_tokens"]>approval.max_input_tokens or units["output_tokens"]>approval.max_output_tokens:
                raise ValueError("Usage exceeds local bound")
            try:
                value=restore_result(value,restore,
                    media_input=isinstance(projected["input"][1]["content"],list))
            except (ValueError,TypeError,KeyError,AttributeError):
                value=None
            return ident,units,value
        except Rejected:
            raise
        except Exception:
            if response_received and not project_released:
                project_scheduler.release_project(engine,project_id,reservation_id)
            raise

    # No eligible untried key remains. Busy projects wait for a free slot;
    # quota-limited projects are retried after their provider-specified delay.
    try:
        state=project_scheduler.project_pool_status(engine,s)
    except Exception:
        state={}
    configured=state.get("configured",project_count)
    if configured and state.get("disabled",0)>=configured:
        raise Rejected(403,invalid_key=True,reason="All configured Gemini API keys are disabled or have lost project access")
    if last_rejection and last_rejection.retryable:
        raise Rejected(429,retry_after=str(last_rejection.delay),
            reason="All eligible Gemini projects reached quota; the task is queued for retry")
    if attempted and state.get("available",0)>0:
        raise Rejected(429,retry_after="1",
            reason="All currently available Gemini keys were already tried; retrying with the least-recently-used key")
    if state.get("busy",0) or state.get("cooling_down",0):
        raise Rejected(429,retry_after="1",reason="All Gemini API keys are busy or cooling down")
    if last_rejection and last_rejection.disable_project:
        raise Rejected(403,invalid_key=True,reason="No usable Gemini API key or project access remains")
    raise Rejected(429,retry_after="1",reason="No Gemini API key is currently available")
