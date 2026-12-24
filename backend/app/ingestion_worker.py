"""Durable one-Graph-page-at-a-time comment worker.

Run in a *separate* Render background worker:
    cd backend && python -m app.ingestion_worker

Uses Neon PostgreSQL for its durable queue (no Redis required for this phase).
Each claim has a lease; the cursor, comment upserts, and progress commit in the
same database transaction. A crash may repeat a Graph call but not duplicate
persisted comments. Nothing is queued unless COMMENT_INGESTION_ENABLED=true.
"""
from __future__ import annotations

import argparse
import logging
import random
import signal
import time
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import httpx
from sqlalchemy import and_, or_, select, func, text
from fastapi import HTTPException
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from .comments import fetch_comment_batch
from .config import Settings, get_settings
from .db import get_engine
from .facebook_service import MetaAPIError, require_facebook_setup
from .models import CommentIngestionJob, SocialAuthor, SocialComment, SocialConnection, SocialPost, PostSyncState, CommentVersion, OutboxEvent
from .comment_versions import persist_page, sync_state
from .batch_boundary import open_batch, advance_preparation, _try_close
from .reconciliation import enqueue_due
from .webhook_worker import process_one_event
from .media_storage import storage_configured
from .models import PostSyncSchedule, Workspace
from .run_state import run_gate,run_record
from .posts_service import decrypt_page_token

log = logging.getLogger("safesphere.ingestion")
LEASE_SECONDS = 120
MAX_RETRIES = 8
MAX_PAGES_PER_JOB = 20000   # safety guard; ~2 million items if every page returns 100
WORKER_SLEEP_SECONDS = 1.0


class AnalysisDeferred(Exception):
    pass


class ConnectionUnavailable(Exception):
    """A permanently unusable/disconnected Page; no credentials in its message."""


def _claim_job(engine, *, allow_analysis=False, real_only=False, workspace_id=None, job_id=None) -> tuple[UUID, str] | None:
    if real_only and not (allow_analysis and workspace_id and job_id):
        raise ValueError("Real history requires explicit workspace and job")
    profile = 'real' if real_only else 'synthetic'
    now = datetime.now(timezone.utc)
    with Session(engine) as db:
        job = db.scalar(
            select(CommentIngestionJob)
            .where(
                CommentIngestionJob.execution_kind.in_(("analysis",) if real_only else ("preparation", "analysis") if allow_analysis else ("preparation",)),
                (CommentIngestionJob.workspace_id==workspace_id) if workspace_id else True,
                (CommentIngestionJob.id==job_id) if job_id else True,
                or_(CommentIngestionJob.execution_kind=="preparation", text("EXISTS(SELECT 1 FROM analysis_runs r WHERE r.job_id=comment_ingestion_jobs.id AND r.status='active' AND r.budget_approved AND r.profile=:profile)").bindparams(profile=profile)),
                or_(
                    and_(
                        CommentIngestionJob.status.in_(("pending", "retry")),
                        CommentIngestionJob.available_at <= now,
                    ),
                    and_(
                        CommentIngestionJob.status == "running",
                        CommentIngestionJob.lease_until < now,
                    ),
                )
            )
            .order_by(CommentIngestionJob.available_at, CommentIngestionJob.created_at)
            .with_for_update(skip_locked=True)
            .limit(1)
        )
        if job is None:
            return None
        lease_owner = uuid4().hex
        job.lease_owner = lease_owner
        job.lease_until = now + timedelta(seconds=LEASE_SECONDS)
        job.status = "running"
        job.attempts += 1
        job.updated_at = now
        sync_state(db, job, now)
        db.commit()
        return job.id, lease_owner


def _source_for_job(engine, job_id: UUID, owner: str) -> tuple[str, str, str | None, str]:
    """Resolve an authorized, connected Page's post and encrypted token."""
    with Session(engine) as db:
        job = db.get(CommentIngestionJob, job_id)
        if job is None or job.status!="running" or job.lease_owner!=owner or not job.lease_until or job.lease_until<=datetime.now(timezone.utc):
            raise ConnectionUnavailable("Ingestion lease unavailable")
        connection = db.get(SocialConnection, job.connection_id)
        post = db.get(SocialPost, job.post_id)
        if (
            connection is None or post is None or connection.is_demo
            or connection.status != "connected" or not connection.encrypted_token
            or connection.workspace_id != job.workspace_id
            or post.workspace_id != job.workspace_id
            or post.connection_id != job.connection_id or post.is_demo
        ):
            raise ConnectionUnavailable("Facebook Page disconnected or post is unavailable")
        workspace = db.get(Workspace, job.workspace_id)
        if (workspace is None or workspace.status!="active" or connection.provider!="facebook"
                or not (connection.capabilities or {}).get("selected")
                or "pages_read_user_content" not in (connection.granted_scopes or [])):
            raise ConnectionUnavailable("Page authorization unavailable")
        if job.execution_kind=="analysis" and not run_gate(db,job.id):
            raise AnalysisDeferred()
        return post.provider_post_id, connection.encrypted_token, job.next_cursor, connection.provider_account_id


def _handle_failure(engine, job_id: UUID, owner: str, reason: str, *, retryable: bool, retry_after: int = 0, local_budget: bool = False) -> None:
    # Never put provider URLs, access tokens, or raw response payloads into jobs/logs.
    now = datetime.now(timezone.utc)
    with Session(engine) as db:
        job = db.scalar(select(CommentIngestionJob).where(
            CommentIngestionJob.id == job_id,
        ).with_for_update())
        if job is None or job.status != "running" or job.lease_owner != owner or not job.lease_until or job.lease_until<=datetime.now(timezone.utc):
            return  # Another worker reclaimed the expired lease.
        if not local_budget:
            job.retry_count += 1
        job.last_error = reason
        job.lease_owner = None
        job.lease_until = None
        job.updated_at = now
        if retryable and (local_budget or job.retry_count <= MAX_RETRIES):
            job.status = "retry"
            seconds = max(retry_after, min(600, 2 ** min(job.retry_count, 9))) + random.uniform(0, 2)
            job.available_at = now + timedelta(seconds=seconds)
        else:
            job.status = "failed"
            job.coverage = "incomplete"
            job.finished_at = now
            if job.execution_kind=="analysis":
                db.execute(text("UPDATE analysis_runs SET status='paused',updated_at=:now WHERE job_id=:j AND status='active'"),
                    {"j":job.id,"now":now})
        sync_state(db, job, now)
        db.commit()


def _recover_cursor(engine, job_id, owner):
    """Restart once; preserve committed observations and original page budget."""
    with Session(engine) as db:
        job = db.scalar(select(CommentIngestionJob).where(CommentIngestionJob.id == job_id).with_for_update())
        if job is None or job.status != "running" or job.lease_owner != owner or not job.lease_until or job.lease_until<=datetime.now(timezone.utc) or job.cursor_restarts >= 1 or not job.next_cursor:
            return False
        now = datetime.now(timezone.utc)
        job.cursor_restarts += 1
        job.next_cursor = None
        job.status = "pending"
        job.lease_owner = job.lease_until = None
        job.last_error = "Continuation rejected; restarting from first page once"
        job.available_at = now + timedelta(seconds=2)
        job.updated_at = now
        sync_state(db,job,now)
        db.commit()
        return True


def _commit_page(engine, job_id: UUID, owner: str, page: dict, credential: str) -> None:
    now = datetime.now(timezone.utc)
    with Session(engine) as db:
        job = db.scalar(
            select(CommentIngestionJob)
            .where(CommentIngestionJob.id == job_id).with_for_update()
        )
        if job is None or job.status != "running" or job.lease_owner != owner or not job.lease_until or job.lease_until<=datetime.now(timezone.utc):
            return  # Lease lost: never persist an old worker's results.

        connection = db.scalar(select(SocialConnection).where(SocialConnection.id == job.connection_id).with_for_update())
        checkpoint = False
        workspace=db.get(Workspace,job.workspace_id)
        scope_invalid=(workspace is None or workspace.status!="active" or connection is None
            or connection.provider!="facebook" or not (connection.capabilities or {}).get("selected")
            or "pages_read_user_content" not in (connection.granted_scopes or []))
        if (scope_invalid or connection.status != "connected" or not connection.encrypted_token
                or connection.is_demo or connection.workspace_id != job.workspace_id or connection.encrypted_token != credential):
            job.status = "cancelled"
            job.coverage = "incomplete"
            job.last_error = "Facebook Page authorization changed during ingestion"
            job.finished_at = now
            if job.execution_kind=="analysis":
                db.execute(text("UPDATE analysis_runs SET status='stopped',monitor_enabled=false,budget_approved=false,updated_at=:now WHERE job_id=:j"),{"j":job.id,"now":now})
        elif job.execution_kind=="analysis" and not run_gate(db,job.id):
            job.status="retry"
            job.available_at=now+timedelta(seconds=5)
            job.last_error="Analysis paused or budget blocked"
        else:
            saved = persist_page(db, job, page["comments"], now)
            checkpoint = True
            job.pages_fetched += 1
            job.comments_fetched += saved.observed
            # Legacy jobs may have unknown historic breakdowns; do not fabricate.
            if job.comments_new is not None:
                job.comments_new += saved.new
                job.comments_changed += saved.changed
                job.comments_unchanged += saved.unchanged
            job.next_cursor = page["next_cursor"]
            job.retry_count = 0
            job.last_error = None
            if job.execution_kind == "analysis":
                open_batch(db,job,saved.members,now)
                # Empty/unavailable-only pages may close immediately, but never
                # bypass a pending member or stage. No model call in transaction.
                _try_close(db,job,now,MAX_PAGES_PER_JOB)
            else:
                advance_preparation(job,now,MAX_PAGES_PER_JOB)
        job.lease_owner = None
        job.lease_until = None
        job.updated_at = now
        sync_state(db, job, now, checkpoint=checkpoint)
        db.commit()


def process_one_page(engine, settings: Settings, *, allow_analysis=False, real_only=False, workspace_id=None, job_id=None) -> bool:
    """Process at most one Graph API page; True means a job was claimed."""
    if real_only and not settings.ai_real_runs_enabled:
        return False
    claim = _claim_job(engine,allow_analysis=allow_analysis,real_only=real_only,workspace_id=workspace_id,job_id=job_id)
    if claim is None:
        return False
    job_id, owner = claim
    try:
        post_id, ciphertext, cursor, page_id = _source_for_job(engine, job_id, owner)
        token = decrypt_page_token(ciphertext, settings)
        with httpx.Client(timeout=15.0, follow_redirects=False) as client:
            result = fetch_comment_batch(client, settings, post_id, token, cursor, page_id=page_id, strict_paging=True)
    except AnalysisDeferred:
        _handle_failure(engine,job_id,owner,"Analysis paused or budget blocked",retryable=True,local_budget=True,retry_after=5)
    except (ConnectionUnavailable, ValueError):
        _handle_failure(engine, job_id, owner, "Facebook Page unavailable; reconnect or reselect it", retryable=False)
    except MetaAPIError as exc:
        if exc.cursor_rejected and _recover_cursor(engine,job_id,owner):
            return True
        # MetaAPIError.detail is intentionally sanitized by facebook_service.
        _handle_failure(
            engine, job_id, owner, exc.detail,
            retryable=exc.status in (429, 502, 503, 504),
            retry_after=exc.retry_after_seconds, local_budget=exc.local_budget,
        )
    except httpx.RequestError:
        _handle_failure(engine, job_id, owner, "Temporary Facebook network error", retryable=True)
    else:
        try:
            _commit_page(engine, job_id, owner, result, ciphertext)
        except ValueError:
            _handle_failure(engine, job_id, owner, "Comment scope or content conflict", retryable=False)
    return True


def check_worker_ready(engine, settings: Settings) -> None:
    """Read-only prerequisite check. No Meta requests, job claims or writes."""
    require_facebook_setup(settings)
    try:
        with engine.connect() as connection:
            # A revision marker alone is insufficient: verify mapped columns
            # on the real relations used by the worker, without reading rows.
            revisions = connection.execute(text("SELECT version_num FROM alembic_version")).scalars().all()
            if len(revisions) != 1 or revisions[0] in ("0001_baseline", "0002_comment_ingestion", "0003_comment_attachments", "0004_comment_versions", "0005_comment_filter_index", "0006_security_lifecycle", "0007_author_metadata", "0008_meta_rate_buckets", "0009_reconciliation", "0010_batch_foundation", "0011_webhook_inbox", "0012_private_media", "0013_processing_queue", "0014_analysis_runs", "0015_progress_statistics"):
                raise RuntimeError("Ingestion schema revision 0016 or compatible successor required")
            for model in (CommentIngestionJob, SocialConnection, SocialPost, SocialAuthor, SocialComment, PostSyncState, CommentVersion, OutboxEvent, PostSyncSchedule):
                connection.execute(select(model).limit(0))
            connection.execute(text("SELECT bucket_key,scope,next_allowed_at,cooldown_until FROM meta_rate_buckets LIMIT 0"))
            connection.execute(text("SELECT id,job_id,page_number,status,member_count FROM analysis_batches LIMIT 0"))
            connection.execute(text("SELECT batch_id,comment_id,content_version,outcome FROM analysis_batch_members LIMIT 0"))
            connection.execute(text("SELECT batch_id,comment_id,content_version,stage,status FROM analysis_batch_stages LIMIT 0"))
            connection.execute(text("SELECT id,post_id,event_key,status,lease_owner FROM webhook_events LIMIT 0"))
            connection.execute(text("SELECT post_id,workspace_id,connection_id,enabled FROM post_webhook_subscriptions LIMIT 0"))
            connection.execute(text("SELECT id,asset_id,content_version,capture_status,capture_lease_owner FROM comment_media LIMIT 0"))
            connection.execute(text("SELECT id,workspace_id,connection_id,sha256_hex,storage_key,status FROM media_assets LIMIT 0"))
            connection.execute(text("SELECT id,asset_id,kind,processor_version FROM media_derivatives LIMIT 0"))
            connection.execute(text("SELECT id,workspace_id,pool,task_key,status,lease_owner FROM processing_tasks LIMIT 0"))
            connection.execute(text("SELECT job_id,status,budget_approved,monitor_enabled FROM analysis_runs LIMIT 0"))
            connection.execute(text("SELECT job_id,comment_id,content_version,owner_batch_id,outcome FROM analysis_run_current LIMIT 0"))
            connection.execute(text("SELECT batch_id,comment_id,content_version,stage,outcome FROM analysis_stage_receipts LIMIT 0"))
            connection.execute(text("SELECT post_id,content_type,source_status,versioned,total FROM post_statistics LIMIT 0"))
            connection.execute(text("SELECT job_id,outcome,total FROM analysis_run_statistics LIMIT 0"))
    except Exception:
        # DB exception strings can include credentials or internal addresses.
        raise RuntimeError("Ingestion database is unreachable or schema is incompatible. Verify reviewed migrations.") from None


def run_worker(*, check_only: bool = False) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        settings = get_settings()
        if not check_only and not settings.comment_ingestion_enabled:
            raise SystemExit("COMMENT_INGESTION_ENABLED must be true to run the ingestion worker")
        engine = get_engine()
        check_worker_ready(engine, settings)
        if getattr(settings,"media_storage_enabled",False) and not storage_configured(settings):
            raise RuntimeError("Private media storage configuration is invalid")
    except HTTPException:
        raise SystemExit("Facebook backend configuration is missing or invalid") from None
    except Exception:
        raise SystemExit("Worker preflight failed: verify database, schema and backend configuration.") from None
    log.info("Worker preflight passed (database/schema/config); ingestion enabled=%s", settings.comment_ingestion_enabled)
    if check_only:
        return
    stopped = False

    def stop(_signum, _frame):
        nonlocal stopped
        stopped = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    log.info("SafeSphere comment ingestion worker started")
    next_scheduler_tick = 0.0
    from .ops import heartbeat
    while not stopped:
        try:
            if time.monotonic() >= next_scheduler_tick:
                next_scheduler_tick = time.monotonic() + 10
                enqueue_due(engine, settings)
            event_worked = process_one_event(engine, settings)
            worked = process_one_page(engine, settings) or event_worked
            heartbeat(engine,settings,'ingestion')
        except Exception:
            # Keep process alive after transient DB failures. Exception bodies
            # must not be logged, as DB/HTTP errors may contain credentials.
            log.error("Ingestion worker iteration failed; will retry")
            heartbeat(engine,settings,"ingestion",error=True)
            worked = False
        if not worked:
            time.sleep(WORKER_SLEEP_SECONDS)
    log.info("SafeSphere comment ingestion worker stopped")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="SafeSphere durable comment ingestion worker")
    parser.add_argument("--check", action="store_true", help="Read-only prerequisite check; never claims jobs or calls Meta")
    run_worker(check_only=parser.parse_args().check)
