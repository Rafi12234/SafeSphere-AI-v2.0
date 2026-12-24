"""Bounded fresh-comment hydration for retrieval-only preparation.

A signed notification is a hint to read current content, never an instruction
to blindly overwrite or delete. The explicitly enabled internal analysis lane
may hydrate while history awaits its barrier; in-flight historical reads defer.
Default production preparation worker still does not activate analysis.
"""
from datetime import datetime, timezone
from uuid import uuid4
from types import SimpleNamespace

import httpx
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .comments import COMMENT_FIELDS, _comment_record
from .comment_versions import persist_page
from .facebook_service import MetaAPIError, graph_get
from .models import SocialConnection, SocialPost, Workspace, PostSyncState
from .posts_service import decrypt_page_token
from .webhooks import allowed, configured, valid_id

ACTIVE = "'pending','running','retry','awaiting_analysis'"

def _claim(engine,allow_analysis=False,scope=None):
    owner=uuid4().hex
    with Session(engine) as db:
        try:
            row=db.execute(text("""SELECT e.id FROM webhook_events e
                WHERE ((e.status IN ('pending','retry') AND e.available_at<=now())
                   OR (e.status='running' AND e.lease_until<now()))
                  AND (CAST(:workspace AS uuid) IS NULL OR (e.workspace_id=CAST(:workspace AS uuid)
                    AND e.connection_id=CAST(:connection AS uuid) AND e.post_id=CAST(:post AS uuid)
                    AND EXISTS(SELECT 1 FROM analysis_runs sr WHERE sr.workspace_id=e.workspace_id
                      AND sr.connection_id=e.connection_id AND sr.post_id=e.post_id AND sr.profile='real'
                      AND sr.status='active' AND sr.monitor_enabled AND sr.budget_approved)))
                  AND NOT EXISTS (SELECT 1 FROM webhook_events other
                    WHERE other.post_id=e.post_id AND other.id<>e.id AND other.status='running')
                  AND NOT EXISTS (SELECT 1 FROM comment_ingestion_jobs j
                    WHERE j.post_id=e.post_id AND j.workspace_id=e.workspace_id
                      AND j.status IN ("""+ACTIVE+""") AND NOT (:allow_analysis AND j.status='awaiting_analysis'
                        AND EXISTS(SELECT 1 FROM analysis_runs r WHERE r.job_id=j.id AND r.status='active' AND r.monitor_enabled AND r.budget_approved)))
                  AND NOT EXISTS(SELECT 1 FROM analysis_runs r WHERE r.workspace_id=e.workspace_id AND r.post_id=e.post_id
                    AND r.status IN ('active','paused') AND NOT (:allow_analysis AND r.status='active' AND r.monitor_enabled AND r.budget_approved))
                ORDER BY e.available_at,e.id LIMIT 1 FOR UPDATE OF e SKIP LOCKED"""),{"allow_analysis":allow_analysis,"workspace":scope[0] if scope else None,
                    "connection":scope[1] if scope else None,"post":scope[2] if scope else None}).scalar_one_or_none()
            if row is None:
                return None
            e=db.execute(text("""UPDATE webhook_events SET status='running',
                lease_owner=:owner,lease_until=now()+interval '120 seconds'
                WHERE id=:id RETURNING *"""),{"id":row,"owner":owner}).mappings().one()
            db.commit()
            return dict(e)
        except IntegrityError:
            db.rollback()
            return None

def _scope(db,e):
    workspace=db.get(Workspace,e["workspace_id"])
    connection=db.get(SocialConnection,e["connection_id"])
    post=db.get(SocialPost,e["post_id"])
    enabled=db.execute(text("SELECT enabled FROM post_webhook_subscriptions WHERE post_id=:p AND workspace_id=:w AND connection_id=:c"),
        {"p":e["post_id"],"w":e["workspace_id"],"c":e["connection_id"]}).scalar_one_or_none()
    if (workspace is None or workspace.status!="active" or not enabled or not allowed(connection)
        or connection.workspace_id!=e["workspace_id"] or post is None or post.is_demo
        or post.workspace_id!=e["workspace_id"] or post.connection_id!=connection.id):
        return None
    return connection,post

def _checkpoint(db,e):
    state=db.get(PostSyncState,e["post_id"])
    return None if state is None else state.last_checkpoint_at

def _active(db,e,*,allow_analysis=False,lock=False):
    params={"p":e["post_id"],"w":e["workspace_id"]}
    jobs=db.execute(text("SELECT id,status FROM comment_ingestion_jobs WHERE post_id=:p AND workspace_id=:w AND status IN ("+ACTIVE+")"+(" FOR UPDATE" if lock else "")),params).mappings().all()
    run=db.execute(text("""SELECT job_id,status,monitor_enabled,budget_approved FROM analysis_runs
        WHERE workspace_id=:w AND post_id=:p AND status IN ('active','paused')"""),params).mappings().one_or_none()
    allowed_run=bool(allow_analysis and run and run["status"]=="active" and run["monitor_enabled"] and run["budget_approved"])
    if run and not allowed_run:
        return True
    return any(not (allowed_run and j["id"]==run["job_id"] and j["status"]=="awaiting_analysis") for j in jobs)


def _finish(db,e,status,error=None,delay=0,charge=False):
    db.execute(text("""UPDATE webhook_events SET status=:status,last_error=:error,
        attempts=attempts+CAST(:charge AS integer),lease_owner=NULL,lease_until=NULL,
        available_at=now()+make_interval(secs=>:delay),
        finished_at=CASE WHEN :status='retry' THEN NULL ELSE now() END
        WHERE id=:id AND lease_owner=:owner AND status='running'"""),
        {"status":status,"error":error,"charge":int(charge),"delay":float(delay),"id":e["id"],"owner":e["lease_owner"]})

def _commit(engine,e,record,credential,checkpoint,error=None,*,allow_analysis=False):
    with Session(engine) as db:
        # Same workspace lock order as disconnect, opt-out and manual enqueue.
        db.scalar(select(Workspace).where(Workspace.id==e["workspace_id"]).with_for_update())
        blocked=_active(db,e,allow_analysis=allow_analysis,lock=True)
        row=db.execute(text("SELECT status,lease_owner,lease_until FROM webhook_events WHERE id=:id FOR UPDATE"),{"id":e["id"]}).mappings().one_or_none()
        if row is None or row["status"]!="running" or row["lease_owner"]!=e["lease_owner"] or row["lease_until"]<=datetime.now(timezone.utc):
            return
        scope=_scope(db,e)
        if scope is None or (credential is not None and scope[0].encrypted_token!=credential):
            _finish(db,e,"cancelled","Page authorization changed")
        elif blocked or _checkpoint(db,e)!=checkpoint:
            _finish(db,e,"retry","History changed during hydration",5)
        elif error is not None:
            if error.local_budget:
                _finish(db,e,"retry","Shared Meta budget deferred event",max(5,error.retry_after_seconds))
            elif error.status in (429,502,503,504) and e["attempts"]<7:
                _finish(db,e,"retry","Provider hydration deferred",max(2**(e["attempts"]+1),error.retry_after_seconds),True)
            else:
                # An inaccessible comment is not proof of deletion. Retain the
                # signed removal observation for operator/reconciliation review.
                _finish(db,e,"review","Removal or access could not be confirmed" if e["verb"]=="remove" else "Comment hydration unavailable",charge=True)
        elif record is None:
            _finish(db,e,"review","Provider identity or content unavailable")
        else:
            # Scope from independently authorized local post; never trust
            # author text or event message as current content.
            try:
                with db.begin_nested():
                    persist_page(db,SimpleNamespace(workspace_id=e["workspace_id"],
                        connection_id=e["connection_id"],post_id=e["post_id"]),[record],datetime.now(timezone.utc))
                _finish(db,e,"completed")
            except ValueError:
                _finish(db,e,"review","Comment scope conflict")
        db.commit()

def process_one_event(engine,settings,*,allow_analysis=False,scope=None):
    if not (configured(settings) and settings.meta_gateway_enabled and settings.comment_ingestion_enabled):
        return False
    if scope is not None and not (allow_analysis and settings.ai_real_runs_enabled):
        return False
    e=_claim(engine,allow_analysis,scope)
    if e is None:
        return False
    credential=None
    checkpoint=None
    with Session(engine) as db:
        scope=_scope(db,e)
        checkpoint=_checkpoint(db,e)
        blocked=_active(db,e,allow_analysis=allow_analysis)
        if scope:
            credential=scope[0].encrypted_token
            page_id=scope[0].provider_account_id
    if scope is None or blocked:
        _commit(engine,e,None,credential,checkpoint,allow_analysis=allow_analysis)
        return True
    record=None
    error=None
    try:
        if not valid_id(e["provider_comment_id"]):
            raise ValueError("Invalid comment identifier")
        token=decrypt_page_token(credential,settings)
        with httpx.Client(timeout=15.0,follow_redirects=False) as client:
            fields=COMMENT_FIELDS+(",parent{id}" if settings.facebook_comment_parent_field_enabled else "")
            data=graph_get(client,settings,e["provider_comment_id"],token,params={"fields":fields},page_id=page_id)
        if isinstance(data,dict) and data.get("id")==e["provider_comment_id"]:
            record=_comment_record(data)
    except MetaAPIError as exc:
        error=exc
    except (ValueError,httpx.RequestError):
        error=MetaAPIError("Hydration unavailable",400)
    _commit(engine,e,record,credential,checkpoint,error,allow_analysis=allow_analysis)
    return True
