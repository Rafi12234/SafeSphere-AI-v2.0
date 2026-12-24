"""Owner-controlled local data lifecycle. No Meta deletion or provider writes.

Deletion requests are durable and reviewable; no irreversible automatic purge
or arbitrary retention policy is activated by a migration.
"""
from datetime import datetime, timezone
from typing import Annotated
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import select, text
from sqlalchemy.orm import Session
from .auth import current_user, current_user_response
from .db import get_db
from .facebook import cancel_connection_jobs, _audit
from .models import SocialConnection, Workspace
from .security import verify_password
from .media_retention import review_assets
from . import privacy

router = APIRouter(prefix="/lifecycle", tags=["data-lifecycle"])
SessionDep = Annotated[Session, Depends(get_db)]


class OwnerConfirmation(BaseModel):
    password: str = Field(min_length=1, max_length=1024)


class RetentionInput(OwnerConfirmation):
    days: int = Field(ge=1, le=365)


class PurgeInput(OwnerConfirmation):
    confirmation: str = Field(max_length=100)


def owner_connection(request, db, connection_id, password=None):
    user = current_user(db, request)
    me = current_user_response(db, user)
    if me.role != "owner":
        raise HTTPException(403, "Workspace owner access required")
    if password is not None and not verify_password(password, user.password_hash):
        raise HTTPException(403, "Password confirmation failed")
    db.execute(select(Workspace).where(Workspace.id == me.workspace_id).with_for_update()).scalar_one()
    connection = db.scalar(select(SocialConnection).where(
        SocialConnection.id == connection_id, SocialConnection.workspace_id == me.workspace_id,
        SocialConnection.is_demo.is_(False)))
    if connection is None:
        raise HTTPException(404, "Connection not found")
    return user, me.workspace_id, connection


@router.put("/connections/{connection_id}/retention")
def configure_retention(connection_id: UUID, payload: RetentionInput, request: Request, db: SessionDep):
    user, workspace, conn = owner_connection(request, db, connection_id, payload.password)
    conn.retention_days = payload.days
    _audit(db, workspace, user.id, "privacy.retention_configured", conn.id)
    db.commit()
    return {"days": payload.days, "automatic_purge": False}


@router.get("/connections/{connection_id}")
def lifecycle_status(connection_id: UUID, request: Request, db: SessionDep):
    _, workspace, conn = owner_connection(request, db, connection_id)
    params = {"w": workspace, "c": conn.id}
    row = db.execute(text("""
        SELECT count(*) AS stored_comments,
         count(*) FILTER (WHERE CAST(:days AS integer) IS NOT NULL AND coalesce(last_seen_at,captured_at,created_at)
            < now() - make_interval(days=>CAST(:days AS integer))) AS retention_review_due
        FROM social_comments WHERE workspace_id=:w AND connection_id=:c AND NOT is_demo
    """), {**params, "days": conn.retention_days}).mappings().one()
    requests = db.execute(text("""SELECT id,status,created_at,completed_at FROM data_deletion_requests
        WHERE workspace_id=:w AND connection_id=:c ORDER BY created_at DESC LIMIT 20"""), params).mappings().all()
    return {"retention_days": conn.retention_days, "automatic_purge": False,
            "stored_comments": row["stored_comments"], "retention_review_due": row["retention_review_due"],
            "requests": [dict(r) for r in requests]}


@router.post("/connections/{connection_id}/deletion-requests", status_code=202)
def request_deletion(connection_id: UUID, payload: OwnerConfirmation, request: Request, db: SessionDep):
    user, workspace, conn = owner_connection(request, db, connection_id, payload.password)
    now = datetime.now(timezone.utc)
    cancel_connection_jobs(db, workspace, conn.id, now)
    conn.status = "disconnected"
    conn.encrypted_token = None
    conn.granted_scopes = []
    conn.capabilities = {"selected": False}
    conn.updated_at = now
    params = {"w": workspace, "c": conn.id, "u": user.id}
    existing = db.execute(text("""SELECT id FROM data_deletion_requests WHERE connection_id=:c
        AND workspace_id=:w AND status='pending_review'"""), params).scalar_one_or_none()
    ident = existing or db.execute(text("""INSERT INTO data_deletion_requests(workspace_id,connection_id,requested_by)
        VALUES (:w,:c,:u) RETURNING id"""), params).scalar_one()
    _audit(db, workspace, user.id, "privacy.deletion_requested", conn.id)
    db.commit()
    return {"id": str(ident), "status": "pending_review", "local_access_revoked": True,
            "data_deleted": False, "provider_revoked": False}


@router.post("/connections/{connection_id}/deletion-requests/{request_id}/complete")
def complete_local_deletion(connection_id: UUID, request_id: UUID, payload: PurgeInput,
                            request: Request, db: SessionDep):
    """Explicit owner-approved purge for current prototype data only.

    Refuse if anything references evidence, stored binaries or real analysis.
    Future storage/AI integrations must extend this workflow before activation.
    No Facebook-side deletion, external data or backup erasure is performed.
    """
    user, workspace, conn = owner_connection(request, db, connection_id, payload.password)
    if payload.confirmation != "DELETE LOCAL PAGE DATA":
        raise HTTPException(422, "Exact deletion confirmation required")
    if conn.status != "disconnected" or conn.encrypted_token:
        raise HTTPException(409, "Disconnect the Page before completing deletion")
    params = {"w": workspace, "c": conn.id, "r": request_id}
    state = db.execute(text("""SELECT status FROM data_deletion_requests
        WHERE id=:r AND connection_id=:c AND workspace_id=:w FOR UPDATE"""), params).scalar_one_or_none()
    if state is None:
        raise HTTPException(404, "Deletion request not found")
    if state == "completed":
        return {"status": "completed", "local_data_deleted": True, "backup_erasure_verified": False}
    if state != "pending_review":
        raise HTTPException(409, "Request needs privacy operator review")
    cancel_connection_jobs(db, workspace, conn.id, datetime.now(timezone.utc))
    # Bound deletion to this exact workspace/connection and real rows only.
    # Use a single transaction; do not silently cascade evidence or provider actions.
    comment_scope = "SELECT id FROM social_comments WHERE workspace_id=:w AND connection_id=:c AND NOT is_demo"
    dependencies = db.execute(text("""
        SELECT EXISTS (SELECT 1 FROM evidence_items WHERE workspace_id=:w AND
            (comment_id IN (""" + comment_scope + """) OR media_id IN
             (SELECT id FROM comment_media WHERE workspace_id=:w AND comment_id IN (""" + comment_scope + """))))
        OR EXISTS (SELECT 1 FROM comment_media WHERE workspace_id=:w AND comment_id IN (""" + comment_scope + """) AND storage_key IS NOT NULL)
        OR EXISTS (SELECT 1 FROM ai_model_runs WHERE workspace_id=:w AND comment_id IN (""" + comment_scope + """))
        OR EXISTS (SELECT 1 FROM scan_findings WHERE workspace_id=:w AND comment_id IN (""" + comment_scope + """))
        OR EXISTS (SELECT 1 FROM moderation_actions WHERE workspace_id=:w AND comment_id IN (""" + comment_scope + """))
        OR EXISTS (SELECT 1 FROM incidents WHERE workspace_id=:w AND connection_id=:c AND NOT is_demo)
        OR EXISTS (SELECT 1 FROM analysis_batches WHERE workspace_id=:w AND connection_id=:c)
        OR EXISTS (SELECT 1 FROM media_assets WHERE workspace_id=:w AND connection_id=:c)
    """), params).scalar_one()
    if dependencies or privacy.inventory(db,workspace,conn.id)['operator_review_required']:
        raise HTTPException(409, "Dependent evidence, media or analysis requires privacy operator review")
    db.execute(text("UPDATE social_comments SET parent_comment_id=NULL WHERE workspace_id=:w AND connection_id=:c AND NOT is_demo"), params)
    deleted = db.execute(text("DELETE FROM social_comments WHERE workspace_id=:w AND connection_id=:c AND NOT is_demo"), params).rowcount
    db.execute(text("""DELETE FROM social_authors a WHERE a.workspace_id=:w AND a.connection_id=:c AND NOT a.is_demo
        AND NOT EXISTS (SELECT 1 FROM social_comments sc WHERE sc.author_id=a.id)
        AND NOT EXISTS (SELECT 1 FROM incidents i WHERE i.author_id=a.id)"""), params)
    db.execute(text("DELETE FROM webhook_events WHERE workspace_id=:w AND connection_id=:c"), params)
    db.execute(text("DELETE FROM post_webhook_subscriptions WHERE workspace_id=:w AND connection_id=:c"), params)
    db.execute(text("DELETE FROM post_sync_schedules WHERE workspace_id=:w AND connection_id=:c"), params)
    db.execute(text("DELETE FROM post_sync_state WHERE workspace_id=:w AND connection_id=:c"), params)
    db.execute(text("DELETE FROM comment_ingestion_jobs WHERE workspace_id=:w AND connection_id=:c"), params)
    # Cached real post content is also platform data. Keep only post IDs needed
    # for explicitly fictional scan history; remove metadata on those rows.
    db.execute(text("""UPDATE social_posts SET caption=NULL, thumbnail_url=NULL, permalink=NULL,
        published_at=NULL, comment_count=NULL, last_synced_at=NULL
        WHERE workspace_id=:w AND connection_id=:c AND NOT is_demo"""), params)
    db.execute(text("""UPDATE data_deletion_requests SET status='completed',completed_at=now()
        WHERE id=:r AND workspace_id=:w AND connection_id=:c"""), params)
    _audit(db, workspace, user.id, "privacy.local_comment_data_purged", conn.id)
    db.commit()
    return {"status": "completed", "local_data_deleted": True, "comments_deleted": deleted,
            "backup_erasure_verified": False, "provider_data_deleted": False}

@router.get("/connections/{connection_id}/media-retention")
def media_retention_status(connection_id: UUID,request: Request,db: SessionDep,
                           after_id: UUID|None=Query(default=None),limit: int=Query(default=25,ge=1,le=100)):
    _,workspace,conn=owner_connection(request,db,connection_id)
    return review_assets(db,workspace,conn.id,conn.retention_days,after=after_id,limit=limit)

@router.get('/connections/{connection_id}/deletion-review')
def deletion_review(connection_id:UUID,request:Request,db:SessionDep):
    _,workspace,conn=owner_connection(request,db,connection_id)
    return privacy.inventory(db,workspace,conn.id)
