"""Bounded provider-order refresh, not a complete delta feed."""
from datetime import datetime, timedelta, timezone
from sqlalchemy import select
from sqlalchemy.orm import Session
from .comment_versions import sync_state
from .batch_boundary import ACTIVE_JOB_STATUSES
from .run_state import owns_post
from .models import CommentIngestionJob, PostSyncSchedule, PostSyncState, SocialConnection, SocialPost, Workspace

ACTIVE = ACTIVE_JOB_STATUSES


def scheduler_ready(settings):
    return bool(settings.comment_ingestion_enabled and settings.meta_gateway_enabled and settings.comment_scheduler_enabled)


def schedule_json(schedule):
    if schedule is None:
        return None
    return {"enabled": schedule.enabled, "interval_minutes": schedule.interval_minutes,
            "page_budget": schedule.page_budget, "next_due_at": schedule.next_due_at.isoformat()}


def has_history(db, post_id, workspace_id, connection_id):
    return db.scalar(select(PostSyncState.last_success_at).where(
        PostSyncState.post_id == post_id, PostSyncState.workspace_id == workspace_id,
        PostSyncState.connection_id == connection_id)) is not None


def enqueue_due(engine, settings, *, now=None):
    if not scheduler_ready(settings):
        return 0
    now = now or datetime.now(timezone.utc)
    with Session(engine) as db:
        candidates = db.execute(select(PostSyncSchedule.post_id, PostSyncSchedule.workspace_id)
            .where(PostSyncSchedule.enabled.is_(True), PostSyncSchedule.next_due_at <= now)
            .order_by(PostSyncSchedule.next_due_at, PostSyncSchedule.post_id).limit(8)).all()
    created = 0
    for post_id, workspace_id in candidates:
        with Session(engine) as db:
            workspace = db.scalar(select(Workspace).where(Workspace.id == workspace_id).with_for_update(skip_locked=True))
            if workspace is None:
                continue
            schedule = db.scalar(select(PostSyncSchedule).where(PostSyncSchedule.post_id == post_id,
                PostSyncSchedule.workspace_id == workspace_id).with_for_update())
            if schedule is None or not schedule.enabled or schedule.next_due_at > now:
                continue
            conn = db.get(SocialConnection, schedule.connection_id)
            post = db.get(SocialPost, post_id)
            valid = (workspace.status == "active" and conn is not None and post is not None
                and conn.workspace_id == workspace_id and post.workspace_id == workspace_id
                and post.connection_id == conn.id and conn.provider == "facebook"
                and not conn.is_demo and not post.is_demo and conn.status == "connected"
                and bool(conn.encrypted_token) and bool((conn.capabilities or {}).get("selected"))
                and "pages_read_user_content" in (conn.granted_scopes or [])
                and has_history(db,post_id,workspace_id,conn.id))
            if not valid:
                schedule.enabled = False
                schedule.updated_at = now
                db.commit()
                continue
            active = db.scalar(select(CommentIngestionJob.id).where(
                CommentIngestionJob.post_id == post_id, CommentIngestionJob.workspace_id == workspace_id,
                CommentIngestionJob.connection_id == conn.id, CommentIngestionJob.status.in_(ACTIVE)).limit(1))
            schedule.next_due_at = now + timedelta(minutes=schedule.interval_minutes)
            schedule.updated_at = now
            if active is None and not owns_post(db,workspace_id,post_id):
                job = CommentIngestionJob(workspace_id=workspace_id,connection_id=conn.id,
                    post_id=post_id,status="pending",execution_kind="preparation",sync_mode="window",page_budget=schedule.page_budget)
                db.add(job)
                db.flush()
                sync_state(db,job,now)
                created += 1
            db.commit()
    return created
