"""Tenant-scoped APIs for persistent real Facebook comment ingestion.

API requests enqueue work and return immediately; only the separately deployed
worker calls Meta repeatedly. GET comments uses chronological keyset pagination, never
OFFSET or an unbounded query. Existing fictional scan endpoints remain separate.
"""
from datetime import datetime, timedelta, timezone
from typing import Annotated, Literal
import base64
import binascii
import json
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import and_, select, tuple_
from sqlalchemy.orm import Session

from .config import get_settings
from .authors import author_view
from .comment_versions import sync_state
from .batch_boundary import ACTIVE_JOB_STATUSES
from .run_state import owns_post
from .reconciliation import has_history, schedule_json, scheduler_ready
from .stored_media import page_media,view_attachment
from .progress_statistics import post_progress
from .db import get_db
from .facebook import _require_origin, _workspace_context
from .models import AuditLog, CommentIngestionJob, SocialComment, SocialPost, Workspace, PostSyncState, SocialAuthor, PostSyncSchedule
from .posts import _selected_connection

router = APIRouter(prefix="/ingestion", tags=["comment-ingestion"])
SessionDep = Annotated[Session, Depends(get_db)]
ACTIVE_STATUSES = ACTIVE_JOB_STATUSES


class EnqueueInput(BaseModel):
    post_ids: list[UUID] = Field(min_length=1, max_length=25)
    mode: Literal["history", "window"] = "history"
    page_budget: int = Field(default=3, ge=1, le=10)


class ScheduleInput(BaseModel):
    enabled: bool
    interval_minutes: int = Field(default=60, ge=15, le=1440)
    page_budget: int = Field(default=3, ge=1, le=10)


def _job_json(job: CommentIngestionJob) -> dict:
    return {
        "id": str(job.id),
        "post_id": str(job.post_id),
        "status": job.status,
        "sync_mode": job.sync_mode,
        "execution_kind": job.execution_kind,
        "page_budget": job.page_budget,
        "coverage": job.coverage,
        "cursor_restarts": job.cursor_restarts,
        "pages_fetched": job.pages_fetched,
        "comments_fetched": job.comments_fetched,
        "comments_new": job.comments_new,
        "comments_changed": job.comments_changed,
        "comments_unchanged": job.comments_unchanged,
        "retry_count": job.retry_count,
        "last_error": job.last_error,
        "created_at": job.created_at.isoformat(),
        "updated_at": job.updated_at.isoformat(),
        "finished_at": job.finished_at.isoformat() if job.finished_at else None,
    }


@router.post("/jobs", status_code=202)
def enqueue_comment_ingestion(payload: EnqueueInput, request: Request, db: SessionDep):
    settings = get_settings()
    _require_origin(request, settings)
    user_id, workspace_id = _workspace_context(request, db, manage=True)
    if not settings.comment_ingestion_enabled:
        raise HTTPException(503, "Persistent comment ingestion is not enabled. Apply the migration and configure a background worker first.")
    if len(payload.post_ids) != len(set(payload.post_ids)):
        raise HTTPException(422, "Duplicate post IDs are not allowed")

    # Serialize enqueue with Page selection and concurrent enqueue requests
    # within one workspace; unique partial DB index provides a second guard.
    db.scalar(select(Workspace).where(Workspace.id == workspace_id).with_for_update())
    connection = _selected_connection(db, workspace_id)
    if connection is None or connection.status != "connected" or connection.is_demo or not connection.encrypted_token:
        raise HTTPException(409, "Connect and select a real Facebook Page first")

    posts = db.scalars(select(SocialPost).where(
        SocialPost.workspace_id == workspace_id,
        SocialPost.connection_id == connection.id,
        SocialPost.id.in_(payload.post_ids),
        SocialPost.is_demo.is_(False),
    )).all()
    if len(posts) != len(payload.post_ids):
        raise HTTPException(404, "Some selected posts are unavailable in this workspace")

    if any(owns_post(db,workspace_id,post.id) for post in posts):
        raise HTTPException(409,"An analysis run already owns this post")
    if payload.mode == "window":
        if not settings.meta_gateway_enabled:
            raise HTTPException(409, "Enable the shared Meta gateway before bounded refresh")
        if any(not has_history(db, post.id, workspace_id, connection.id) for post in posts):
            raise HTTPException(409, "Complete initial history before requesting a bounded refresh")
    existing = db.scalars(select(CommentIngestionJob).where(
        CommentIngestionJob.workspace_id == workspace_id,
        CommentIngestionJob.post_id.in_(payload.post_ids),
        CommentIngestionJob.status.in_(ACTIVE_STATUSES),
    )).all()
    active = {row.post_id: row for row in existing}
    jobs = []
    created = []
    for post in posts:
        job = active.get(post.id)
        if job is not None and job.execution_kind != "preparation":
            raise HTTPException(409, "An analysis-controlled job already owns this post")
        if job is None:
            job = CommentIngestionJob(
                workspace_id=workspace_id,
                connection_id=connection.id,
                post_id=post.id,
                created_by=user_id,
                status="pending",
                execution_kind="preparation",
                sync_mode=payload.mode,
                page_budget=payload.page_budget if payload.mode == "window" else None,
            )
            db.add(job)
            created.append(job)
        jobs.append(job)
    db.flush()
    for job in created:
        sync_state(db, job, datetime.now(timezone.utc))
    # Idempotent replays do not create another business-effect audit row.
    if created:
        db.add(AuditLog(
            workspace_id=workspace_id,
            actor_user_id=user_id,
            event_type="facebook.comments_ingestion_queued",
            object_type="social_connection",
            object_id=connection.id,
            metadata_json={"post_count": len(created)},
        ))
    # Capture response under the same scope/lock; avoid a post-commit reload.
    result={"jobs": [_job_json(job) for job in jobs]}
    db.commit()
    return result


@router.get("/jobs")
def list_comment_ingestion_jobs(
    request: Request, db: SessionDep,
    limit: int = Query(default=50, ge=1, le=100),
):
    _, workspace_id = _workspace_context(request, db)
    if not get_settings().comment_ingestion_enabled:
        return {"enabled": False, "jobs": []}
    jobs = db.scalars(
        select(CommentIngestionJob)
        .where(CommentIngestionJob.workspace_id == workspace_id)
        .order_by(CommentIngestionJob.created_at.desc(), CommentIngestionJob.id.desc())
        .limit(limit)
    ).all()
    return {"enabled": True, "jobs": [_job_json(job) for job in jobs]}


@router.get("/jobs/{job_id}")
def get_comment_ingestion_job(job_id: UUID, request: Request, db: SessionDep):
    _, workspace_id = _workspace_context(request, db)
    if not get_settings().comment_ingestion_enabled:
        raise HTTPException(503, "Persistent ingestion is disabled")
    job = db.scalar(select(CommentIngestionJob).where(
        CommentIngestionJob.id == job_id,
        CommentIngestionJob.workspace_id == workspace_id,
    ))
    if job is None:
        raise HTTPException(404, "Ingestion job not found")
    return _job_json(job)


ContentFilter = Literal["all", "text", "image", "gif", "video", "mixed", "unknown"]


def _authorized_posts(db, workspace_id, post_ids):
    connection = _selected_connection(db, workspace_id)
    if connection is None or connection.status != "connected" or connection.is_demo or not connection.encrypted_token:
        raise HTTPException(404, "Post not found for the active authorized Page")
    posts = db.scalars(select(SocialPost).where(
        SocialPost.id.in_(post_ids),
        SocialPost.workspace_id == workspace_id,
        SocialPost.connection_id == connection.id,
        SocialPost.is_demo.is_(False),
    )).all()
    if len(posts) != len(set(post_ids)):
        raise HTTPException(404, "Post not found for the active authorized Page")
    return connection, posts


def _iso(stamp):
    return stamp.isoformat() if stamp is not None else None


@router.put("/posts/{post_id}/schedule")
def configure_schedule(post_id: UUID, payload: ScheduleInput, request: Request, db: SessionDep):
    settings = get_settings()
    user_id, workspace_id = _workspace_context(request, db, manage=True)
    db.scalar(select(Workspace).where(Workspace.id == workspace_id).with_for_update())
    connection, _ = _authorized_posts(db, workspace_id, [post_id])
    if payload.enabled:
        if not scheduler_ready(settings):
            raise HTTPException(409, "Enable ingestion, shared Meta gateway and scheduler first")
        if "pages_read_user_content" not in (connection.granted_scopes or []):
            raise HTTPException(403, "Verified comment-read permission required")
        if not has_history(db, post_id, workspace_id, connection.id):
            raise HTTPException(409, "Complete initial history before scheduling")
    schedule = db.scalar(select(PostSyncSchedule).where(PostSyncSchedule.post_id == post_id,
        PostSyncSchedule.workspace_id == workspace_id, PostSyncSchedule.connection_id == connection.id).with_for_update())
    now = datetime.now(timezone.utc)
    if schedule is None:
        schedule = PostSyncSchedule(post_id=post_id,workspace_id=workspace_id,connection_id=connection.id)
        db.add(schedule)
    schedule.enabled = payload.enabled
    schedule.interval_minutes = payload.interval_minutes
    schedule.page_budget = payload.page_budget
    schedule.next_due_at = now + timedelta(minutes=payload.interval_minutes)
    schedule.updated_at = now
    db.add(AuditLog(workspace_id=workspace_id,actor_user_id=user_id,event_type="facebook.sync_schedule_changed",
        object_type="social_post",object_id=post_id,metadata_json={"enabled":payload.enabled}))
    db.commit()
    return {"schedule": schedule_json(schedule)}


@router.get("/posts/status")
def selected_post_ingestion_status(
    request: Request, db: SessionDep,
    post_ids: list[UUID] = Query(min_length=1, max_length=25),
):
    _, workspace_id = _workspace_context(request, db)
    if not get_settings().comment_ingestion_enabled:
        return {"enabled": False, "posts": []}
    if len(set(post_ids)) != len(post_ids):
        raise HTTPException(422, "Duplicate post IDs are not allowed")
    connection, posts = _authorized_posts(db, workspace_id, post_ids)
    progress = post_progress(db,workspace_id,connection.id,posts)
    rows = db.execute(
        select(PostSyncState, CommentIngestionJob)
        .outerjoin(CommentIngestionJob, and_(
            CommentIngestionJob.id == PostSyncState.last_job_id,
            CommentIngestionJob.workspace_id == PostSyncState.workspace_id,
            CommentIngestionJob.connection_id == PostSyncState.connection_id,
            CommentIngestionJob.post_id == PostSyncState.post_id,
        ))
        .where(PostSyncState.workspace_id == workspace_id,
               PostSyncState.connection_id == connection.id,
               PostSyncState.post_id.in_(post_ids))
    ).all()
    by_post = {state.post_id: (state, job) for state, job in rows}
    schedules = {s.post_id: s for s in db.scalars(select(PostSyncSchedule).where(
        PostSyncSchedule.workspace_id == workspace_id, PostSyncSchedule.connection_id == connection.id,
        PostSyncSchedule.post_id.in_(post_ids))).all()}
    result = []
    for post_id in post_ids:
        state, job = by_post.get(post_id, (None, None))
        result.append({
            "post_id": str(post_id),
            "progress": progress[post_id],
            "status": state.status if state else "not_imported",
            "last_checkpoint_at": _iso(state.last_checkpoint_at) if state else None,
            "last_success_at": _iso(state.last_success_at) if state else None,
            "last_window_success_at": _iso(state.last_window_success_at) if state else None,
            "schedule": schedule_json(schedules.get(post_id)),
            "last_error": state.last_error if state else None,
            "job": _job_json(job) if job else None,
        })
    return {"enabled": True, "posts": result, "scheduler_enabled": scheduler_ready(get_settings()),
            "window_enabled": get_settings().meta_gateway_enabled}


def _encode_cursor(row, post_id, content_type):
    payload = [1, str(post_id), content_type, _iso(row.published_at), str(row.id)]
    return base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode()).decode().rstrip("=")


def _decode_cursor(cursor, post_id, content_type):
    try:
        payload = json.loads(base64.b64decode(cursor + "=" * (-len(cursor) % 4), altchars=b"-_", validate=True))
        if not isinstance(payload, list) or len(payload) != 5 or payload[:3] != [1, str(post_id), content_type]:
            raise ValueError
        stamp = datetime.fromisoformat(payload[3]) if payload[3] is not None else None
        if stamp is not None and stamp.tzinfo is None:
            raise ValueError
        return stamp, UUID(payload[4])
    except (ValueError, TypeError, AttributeError, UnicodeError, OverflowError, binascii.Error):
        raise HTTPException(422, "Invalid comment cursor; refresh the stored list") from None


def _timeline_criteria(workspace_id, connection_id, post_id, content_type):
    criteria = [
        SocialComment.workspace_id == workspace_id,
        SocialComment.connection_id == connection_id,
        SocialComment.post_id == post_id,
        # PostgreSQL partial timeline indexes use WHERE is_demo=false.
        # IS FALSE is semantically equivalent for this NOT NULL column but
        # does not imply that predicate to PostgreSQL's partial-index planner.
        ~SocialComment.is_demo,
    ]
    if content_type != "all":
        criteria.append(SocialComment.content_type == content_type)
    return criteria


def _timeline_statement(criteria, position=None):
    ordered = select(SocialComment).where(*criteria).order_by(
        SocialComment.published_at.desc().nullslast(), SocialComment.id.desc()
    )
    if position is None:
        return ordered
    stamp, ident = position
    if stamp is None:
        return ordered.where(SocialComment.published_at.is_(None), SocialComment.id < ident)
    return ordered.where(
        SocialComment.published_at.is_not(None),
        tuple_(SocialComment.published_at, SocialComment.id) < tuple_(stamp, ident),
    )


def _timeline_page(db, criteria, limit, position):
    # A second bounded query crosses into NULL dates; no OFFSET or unbounded OR.
    rows = db.scalars(_timeline_statement(criteria, position).limit(limit)).all()
    if position is not None and position[0] is not None and len(rows) < limit:
        null_tail = _timeline_statement([*criteria, SocialComment.published_at.is_(None)])
        rows += db.scalars(null_tail.limit(limit - len(rows))).all()
    return rows


@router.get("/posts/{post_id}/comments")
def list_stored_comments(
    post_id: UUID, request: Request, db: SessionDep,
    limit: int = Query(default=50, ge=1, le=100),
    cursor: str | None = Query(default=None, min_length=1, max_length=512),
    content_type: ContentFilter = Query(default="all"),
    after_id: UUID | None = Query(default=None),
):
    _, workspace_id = _workspace_context(request, db)
    settings = get_settings()
    if not settings.comment_ingestion_enabled:
        return {"comments": [], "has_more": False, "next_cursor": None, "next_after_id": None, "enabled": False}
    connection, _ = _authorized_posts(db, workspace_id, [post_id])
    criteria = _timeline_criteria(workspace_id, connection.id, post_id, content_type)
    if cursor and after_id:
        raise HTTPException(422, "Supply only one comment cursor")
    position = _decode_cursor(cursor, post_id, content_type) if cursor else None
    if after_id is not None:
        # Legacy UUID clients may continue paging in the new timeline order,
        # but the anchor must exist in exactly the authorized filtered scope.
        anchor = db.scalar(select(SocialComment).where(*criteria, SocialComment.id == after_id))
        if anchor is None:
            raise HTTPException(422, "Comment cursor is no longer available; refresh the stored list")
        position = (anchor.published_at, anchor.id)
    rows = _timeline_page(db, criteria, limit + 1, position)
    has_more = len(rows) > limit
    visible = rows[:limit]
    media = page_media(db,workspace_id,connection.id,post_id,visible)
    author_ids = {comment.author_id for comment in visible if comment.author_id is not None}
    authors = {author.id: author for author in db.scalars(select(SocialAuthor).where(
        SocialAuthor.id.in_(author_ids), SocialAuthor.workspace_id == workspace_id,
        SocialAuthor.connection_id == connection.id, SocialAuthor.is_demo.is_(False),
        SocialAuthor.identity_quality == "provider_id", SocialAuthor.provider_author_id.is_not(None),
    )).all()} if author_ids else {}
    return {
        "enabled": True,
        "post_id": str(post_id),
        "comments": [{
            "id": str(comment.id),
            "message": comment.comment_text,
            "content_type": comment.content_type,
            "attachment": view_attachment(comment,media,settings,workspace_id,comment.connection_id,comment.post_id),
            "permalink": comment.permalink,
            "author_name": comment.author_display_name,
            "author": author_view(authors.get(comment.author_id)),
            "created_time": _iso(comment.published_at),
            "provider_comment_id": comment.provider_comment_id,
            "content_version": comment.current_version,
            "source_status": comment.source_status,
            "parent_comment_id": str(comment.parent_comment_id) if comment.parent_comment_id else None,
        } for comment in visible],
        "has_more": has_more,
        "next_cursor": _encode_cursor(visible[-1], post_id, content_type) if has_more and visible else None,
        "next_after_id": str(visible[-1].id) if has_more and visible else None,
    }
