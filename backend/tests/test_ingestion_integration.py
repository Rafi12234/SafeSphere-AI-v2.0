"""Disposable PostgreSQL integration checks for durable real-comment ingestion.

No external Meta API calls. Only run on CI's PostgreSQL with explicitly enabled
SAFESPHERE_RUN_DB_TESTS=1. Does not create or alter production data.
"""
import os
from uuid import UUID, uuid4

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import ingestion, ingestion_worker
from app.config import get_settings
from app.db import get_engine
from app.main import app
from app.models import CommentIngestionJob, SocialAuthor, SocialComment, SocialConnection, SocialPost, CommentVersion, OutboxEvent, PostSyncState
from app.posts_service import decrypt_page_token
from app.facebook_service import encrypt_page_token

pytestmark = pytest.mark.skipif(
    os.getenv("SAFESPHERE_RUN_DB_TESTS") != "1",
    reason="Requires disposable PostgreSQL with applied 0002 migration",
)
ORIGIN = "http://localhost:3000"


def account() -> tuple[TestClient, UUID]:
    client = TestClient(app, base_url=ORIGIN)
    response = client.post("/auth/register", json={
        "email": "ingestion-" + uuid4().hex + "@example.org",
        "password": "safe-test-password-123456",
        "display_name": "Disposable Test Account",
    }, headers={"Origin": ORIGIN})
    assert response.status_code == 201, response.text
    return client, UUID(response.json()["workspace_id"])


def fixture_page(workspace_id: UUID, settings) -> tuple[UUID, UUID]:
    connection_id, post_id = uuid4(), uuid4()
    with Session(get_engine()) as db:
        db.add(SocialConnection(
            id=connection_id,
            workspace_id=workspace_id,
            provider="facebook",
            provider_account_id="111" + uuid4().hex[:15],
            display_name="CI Authorized Page",
            status="connected",
            is_demo=False,
            encrypted_token=encrypt_page_token("only-for-ci-test", settings),
            capabilities={"selected": True, "read_only": True},
            granted_scopes=["pages_show_list", "pages_read_engagement", "pages_read_user_content"],
        ))
        db.add(SocialPost(
            id=post_id,
            workspace_id=workspace_id,
            connection_id=connection_id,
            provider_post_id="123456_789012",
            caption="Safe CI post",
            is_demo=False,
        ))
        db.commit()
    return connection_id, post_id


def test_queue_resumption_deduplication_and_isolation(monkeypatch):
    settings = get_settings().model_copy(update={
        "comment_ingestion_enabled": True,
        "facebook_token_encryption_key": Fernet.generate_key().decode("ascii"),
    })
    monkeypatch.setattr(ingestion, "get_settings", lambda: settings)
    client, workspace = account()
    connection_id, post_id = fixture_page(workspace, settings)

    body = {"post_ids": [str(post_id)]}
    first = client.post("/ingestion/jobs", json=body, headers={"Origin": ORIGIN})
    assert first.status_code == 202, first.text
    job_id = first.json()["jobs"][0]["id"]
    assert first.json()["jobs"][0]["status"] == "pending"

    repeated = client.post("/ingestion/jobs", json=body, headers={"Origin": ORIGIN})
    assert repeated.status_code == 202
    assert repeated.json()["jobs"][0]["id"] == job_id

    calls = []
    def fake_fetch(client_http, settings_used, post_id_graph, token, after, **kwargs):
        assert post_id_graph == "123456_789012"
        assert token == "only-for-ci-test"
        calls.append(after)
        if after is None:
            return {"comments": [
                {"id": "c1", "message": "প্রথম মন্তব্য", "created_time": "2026-11-28T09:00:00+0000",
                 "author_name": "Bangla user", "author_provider_id": "author-1"},
                {"id": "c2", "message": "Second comment", "created_time": "2026-11-28T09:01:00+0000",
                 "author_name": "Anonymous", "author_provider_id": None},
            ], "next_cursor": "cursor-2"}
        assert after == "cursor-2"
        return {"comments": [
            {"id": "c1", "message": "Updated comment", "created_time": "2026-11-28T09:00:00+0000",
             "author_name": "Bangla user", "author_provider_id": "author-1"},
            {"id": "c3", "message": "", "created_time": "2026-11-28T09:02:00+0000",
             "author_name": None, "author_provider_id": None, "content_type": "image",
             "attachment": {"media_type": "image", "provider_type": "photo",
                            "preview_url": "https://scontent.fbcdn.net/test.jpg"},
             "permalink": "https://www.facebook.com/posts/9?comment_id=3", "parent_provider_id": "c1"},
        ], "next_cursor": None}

    monkeypatch.setattr(ingestion_worker, "fetch_comment_batch", fake_fetch)
    assert ingestion_worker.process_one_page(get_engine(), settings) is True
    one = client.get("/ingestion/jobs/" + job_id)
    assert one.status_code == 200
    assert one.json()["status"] == "pending"
    assert one.json()["pages_fetched"] == 1
    assert one.json()["comments_fetched"] == 2
    assert calls == [None]

    # Worker-paced jobs are intentionally delayed for half a second.
    with Session(get_engine()) as db:
        row = db.get(CommentIngestionJob, UUID(job_id))
        row.available_at = row.created_at  # deterministic test without sleeps
        db.commit()
    assert ingestion_worker.process_one_page(get_engine(), settings) is True
    done = client.get("/ingestion/jobs/" + job_id).json()
    assert done["status"] == "completed"
    assert done["pages_fetched"] == 2
    assert done["comments_fetched"] == 4
    assert (done["comments_new"], done["comments_changed"], done["comments_unchanged"]) == (3, 1, 0)
    assert calls == [None, "cursor-2"]

    with Session(get_engine()) as db:
        rows = db.scalars(select(SocialComment).where(
            SocialComment.workspace_id == workspace,
            SocialComment.post_id == post_id,
            SocialComment.is_demo.is_(False),
        )).all()
        assert len(rows) == 3  # c1 upserted; not duplicated
        by_provider = {row.provider_comment_id: row for row in rows}
        assert by_provider["c1"].comment_text == "Updated comment"
        assert by_provider["c1"].current_version == 2
        assert by_provider["c3"].parent_comment_id == by_provider["c1"].id
        assert len(db.scalars(select(CommentVersion).where(CommentVersion.post_id == post_id)).all()) == 4
        assert len(db.scalars(select(OutboxEvent).where(OutboxEvent.post_id == post_id)).all()) == 4
        sync = db.get(PostSyncState, post_id)
        assert sync.status == "completed" and sync.last_success_at is not None and sync.history_cursor is None
        assert by_provider["c2"].author_display_name == "Anonymous"
        assert by_provider["c2"].author_id is None  # No invented author identity
        assert by_provider["c3"].content_type == "image"
        assert by_provider["c3"].attachment_metadata["provider_type"] == "photo"
        assert by_provider["c3"].permalink.endswith("comment_id=3")
        assert len(db.scalars(select(SocialAuthor).where(
            SocialAuthor.connection_id == connection_id,
            SocialAuthor.is_demo.is_(False),
        )).all()) == 1

    stored = client.get(f"/ingestion/posts/{post_id}/comments?limit=2")
    assert stored.status_code == 200, stored.text
    assert len(stored.json()["comments"]) == 2
    assert stored.json()["has_more"] is True
    after_id = stored.json()["next_after_id"]
    next_page = client.get(f"/ingestion/posts/{post_id}/comments?limit=2&after_id={after_id}")
    assert next_page.status_code == 200
    assert len(next_page.json()["comments"]) == 1
    assert next_page.json()["has_more"] is False
    all_comments = stored.json()["comments"] + next_page.json()["comments"]
    media = next(item for item in all_comments if item["provider_comment_id"] == "c3")
    assert media["attachment"]["media_type"] == "image"
    assert media["permalink"].endswith("comment_id=3")

    outsider, _ = account()
    assert outsider.get("/ingestion/jobs/" + job_id).status_code == 404
    assert outsider.get(f"/ingestion/posts/{post_id}/comments").status_code == 404
    assert outsider.post("/ingestion/jobs", json=body, headers={"Origin": ORIGIN}).status_code == 409

    # Bad-origin mutations never enqueue data.
    assert client.post("/ingestion/jobs", json=body, headers={"Origin": "https://attacker.example"}).status_code == 403
    client.close()
    outsider.close()


def test_worker_failure_marks_permanent_permission_error(monkeypatch):
    settings = get_settings().model_copy(update={
        "comment_ingestion_enabled": True,
        "facebook_token_encryption_key": Fernet.generate_key().decode("ascii"),
    })
    monkeypatch.setattr(ingestion, "get_settings", lambda: settings)
    client, workspace = account()
    _, post_id = fixture_page(workspace, settings)
    new = client.post("/ingestion/jobs", json={"post_ids": [str(post_id)]}, headers={"Origin": ORIGIN})
    assert new.status_code == 202
    job_id = new.json()["jobs"][0]["id"]

    from app.facebook_service import MetaAPIError
    def deny(*args, **kwargs):
        raise MetaAPIError("Your Facebook account lacks the required Page permissions.", 403)
    monkeypatch.setattr(ingestion_worker, "fetch_comment_batch", deny)
    assert ingestion_worker.process_one_page(get_engine(), settings) is True
    result = client.get("/ingestion/jobs/" + job_id).json()
    assert result["status"] == "failed"
    assert "permissions" in result["last_error"]
    client.close()


def test_worker_readiness_on_disposable_postgres():
    settings = get_settings().model_copy(update={
        "facebook_app_id": "ci-app",
        "facebook_app_secret": "ci-secret",
        "facebook_config_id": "ci-config",
        "facebook_token_encryption_key": Fernet.generate_key().decode("ascii"),
        "comment_ingestion_enabled": False,
    })
    worker_engine = get_engine()
    with Session(worker_engine) as db:
        before = len(db.scalars(select(CommentIngestionJob.id)).all())
    ingestion_worker.check_worker_ready(worker_engine, settings)
    with Session(worker_engine) as db:
        assert len(db.scalars(select(CommentIngestionJob.id)).all()) == before


def test_version_replay_signed_url_change_and_rollback(monkeypatch):
    settings = get_settings().model_copy(update={
        "comment_ingestion_enabled": True,
        "facebook_token_encryption_key": Fernet.generate_key().decode("ascii"),
    })
    monkeypatch.setattr(ingestion, "get_settings", lambda: settings)
    client, workspace = account()
    _, post_id = fixture_page(workspace, settings)
    body = {"post_ids": [str(post_id)]}
    from datetime import datetime, timezone
    from app.comment_versions import persist_page
    media = {"provider_type": "photo", "media_type": "image",
             "source_url": "https://a.fbcdn.net/photo.jpg?oh=old"}
    first = {"id": "same", "message": "", "attachment": media}
    child = {"id": "child", "message": "reply", "parent_provider_id": "later"}
    result = client.post("/ingestion/jobs", json=body, headers={"Origin": ORIGIN})
    job_id = UUID(result.json()["jobs"][0]["id"])
    engine = get_engine()
    monkeypatch.setattr(ingestion_worker, "fetch_comment_batch",
                        lambda *args, **kwargs: {"comments": [first, child], "next_cursor": None})
    assert ingestion_worker.process_one_page(engine, settings)
    second = {**first, "attachment": {**media, "source_url": "https://b.fbcdn.net/photo.jpg?oh=new"}}
    with Session(engine) as db:
        job = db.get(CommentIngestionJob, job_id)
        counts = persist_page(db, job, [second, {"id": "later", "message": "parent"}], datetime.now(timezone.utc))
        assert (counts.new, counts.changed, counts.unchanged) == (1, 0, 1)
        db.rollback()
    with Session(engine) as db:
        assert len(db.scalars(select(CommentVersion).where(CommentVersion.post_id == post_id)).all()) == 2
        assert len(db.scalars(select(OutboxEvent).where(OutboxEvent.post_id == post_id)).all()) == 2
        rows = db.scalars(select(SocialComment).where(SocialComment.post_id == post_id)).all()
        assert len(rows) == 2
    replay = client.post("/ingestion/jobs", json=body, headers={"Origin": ORIGIN})
    monkeypatch.setattr(ingestion_worker, "fetch_comment_batch",
                        lambda *args, **kwargs: {"comments": [second, child, {"id": "later", "message": "parent"}], "next_cursor": None})
    assert ingestion_worker.process_one_page(engine, settings)
    job = client.get("/ingestion/jobs/" + replay.json()["jobs"][0]["id"]).json()
    assert (job["comments_new"], job["comments_changed"], job["comments_unchanged"]) == (1, 0, 2)
    with Session(engine) as db:
        rows = {r.provider_comment_id: r for r in db.scalars(select(SocialComment).where(SocialComment.post_id == post_id))}
        assert rows["same"].current_version == 1
        assert rows["same"].attachment_metadata["source_url"].endswith("oh=new")
        assert rows["child"].parent_comment_id == rows["later"].id
        assert len(db.scalars(select(OutboxEvent).where(OutboxEvent.post_id == post_id)).all()) == 3
    client.close()


def test_stored_timeline_filters_and_scoped_status_without_provider(monkeypatch):
    from app import comments as live_comments
    from datetime import datetime, timezone
    settings = get_settings().model_copy(update={
        "comment_ingestion_enabled": True,
        "facebook_token_encryption_key": Fernet.generate_key().decode("ascii"),
    })
    monkeypatch.setattr(ingestion, "get_settings", lambda: settings)
    client, workspace = account()
    connection_id, post_id = fixture_page(workspace, settings)
    body = {"post_ids": [str(post_id)]}
    job = client.post("/ingestion/jobs", json=body, headers={"Origin": ORIGIN})
    assert job.status_code == 202
    status = client.get("/ingestion/posts/status", params=[("post_ids", str(post_id))])
    assert status.status_code == 200
    assert status.json()["posts"][0]["status"] == "pending"

    batch = [
        {"id": "newer", "message": "new", "created_time": "2026-12-07T12:00:00Z"},
        {"id": "tie1", "message": "same date", "created_time": "2026-12-07T10:00:00Z"},
        {"id": "tie2", "message": "same date", "created_time": "2026-12-07T10:00:00Z"},
        {"id": "undated1", "attachment": {"media_type": "image", "provider_type": "photo"}},
        {"id": "undated2", "message": "unknown time"},
    ]
    monkeypatch.setattr(ingestion_worker, "fetch_comment_batch",
                        lambda *args, **kwargs: {"comments": batch, "next_cursor": None})
    assert ingestion_worker.process_one_page(get_engine(), settings)
    def forbidden(*args, **kwargs):
        raise AssertionError("Stored data read must not call Meta")
    monkeypatch.setattr(live_comments, "fetch_comment_batch", forbidden)
    monkeypatch.setattr(ingestion_worker, "fetch_comment_batch", forbidden)

    status = client.get("/ingestion/posts/status", params=[("post_ids", str(post_id))]).json()["posts"][0]
    assert status["status"] == "completed" and status["last_success_at"]
    assert status["job"]["comments_new"] == 5
    assert "history_cursor" not in status
    url = f"/ingestion/posts/{post_id}/comments"
    expected = []
    with Session(get_engine()) as db:
        expected = [str(row.id) for row in db.scalars(select(SocialComment).where(
            SocialComment.post_id == post_id, SocialComment.is_demo.is_(False)
        ).order_by(SocialComment.published_at.desc().nullslast(), SocialComment.id.desc()))]
    seen = []
    cursor = None
    first_cursor = None
    for _ in range(3):
        params = {"limit": 2}
        if cursor:
            params["cursor"] = cursor
        response = client.get(url, params=params)
        assert response.status_code == 200, response.text
        page = response.json()
        seen.extend(row["id"] for row in page["comments"])
        cursor = page["next_cursor"]
        first_cursor = first_cursor or cursor
    assert cursor is None and seen == expected and len(set(seen)) == 5
    only_images = client.get(url, params={"content_type": "image"}).json()["comments"]
    assert len(only_images) == 1 and only_images[0]["provider_comment_id"] == "undated1"
    assert client.get(url, params={"cursor": first_cursor, "content_type": "image"}).status_code == 422
    assert client.get(url, params={"cursor": "invalid"}).status_code == 422
    assert client.get(url, params={"limit": 101}).status_code == 422
    outsider, _ = account()
    assert outsider.get("/ingestion/posts/status", params=[("post_ids", str(post_id))]).status_code == 404
    assert outsider.get(url).status_code == 404
    with Session(get_engine()) as db:
        conn = db.get(SocialConnection, connection_id)
        conn.status = "disconnected"
        conn.encrypted_token = None
        db.commit()
    assert client.get(url).status_code == 404
    assert client.get("/ingestion/posts/status", params=[("post_ids", str(post_id))]).status_code == 404
    client.close()
    outsider.close()


def test_local_budget_deferral_preserves_provider_retry_budget(monkeypatch):
    settings=get_settings().model_copy(update={"comment_ingestion_enabled":True,
        "facebook_token_encryption_key":Fernet.generate_key().decode()})
    monkeypatch.setattr(ingestion,"get_settings",lambda:settings)
    client,workspace=account()
    _,post_id=fixture_page(workspace,settings)
    job=client.post("/ingestion/jobs",json={"post_ids":[str(post_id)]},headers={"Origin":ORIGIN})
    ident=UUID(job.json()["jobs"][0]["id"])
    from app.facebook_service import MetaAPIError
    def defer(*args,**kwargs):
        raise MetaAPIError("Shared cooldown",429,retry_after_seconds=180,local_budget=True)
    monkeypatch.setattr(ingestion_worker,"fetch_comment_batch",defer)
    assert ingestion_worker.process_one_page(get_engine(),settings)
    with Session(get_engine()) as db:
        row=db.get(CommentIngestionJob,ident)
        assert row.status=="retry" and row.retry_count==0
        assert (row.available_at-row.updated_at).total_seconds()>=180
    client.close()


def test_bounded_refresh_schedule_and_cursor_recovery(monkeypatch):
    from datetime import datetime, timedelta, timezone
    from app.reconciliation import enqueue_due
    from app.models import PostSyncSchedule
    from app.facebook_service import MetaAPIError
    settings = get_settings().model_copy(update={"comment_ingestion_enabled":True,
        "meta_gateway_enabled":True,"comment_scheduler_enabled":True,
        "facebook_token_encryption_key":Fernet.generate_key().decode()})
    monkeypatch.setattr(ingestion,"get_settings",lambda:settings)
    client, workspace=account()
    conn_id,post_id=fixture_page(workspace,settings)
    engine=get_engine()
    headers={"Origin":ORIGIN}
    body={"post_ids":[str(post_id)]}
    schedule_url=f"/ingestion/posts/{post_id}/schedule"
    assert client.post("/ingestion/jobs",json={**body,"mode":"window"},headers=headers).status_code==409
    assert client.put(schedule_url,json={"enabled":True},headers=headers).status_code==409
    first=client.post("/ingestion/jobs",json=body,headers=headers).json()["jobs"][0]
    monkeypatch.setattr(ingestion_worker,"fetch_comment_batch",lambda *a,**k:{
        "comments":[{"id":"first","message":"original"},{"id":"absent","message":"not observed next time"}],"next_cursor":None})
    assert ingestion_worker.process_one_page(engine,settings)
    with Session(engine) as db:
        old_success=db.get(PostSyncState,post_id).last_success_at
    request=client.post("/ingestion/jobs",json={**body,"mode":"window","page_budget":1},headers=headers)
    assert request.status_code==202,request.text
    wid=UUID(request.json()["jobs"][0]["id"])
    monkeypatch.setattr(ingestion_worker,"fetch_comment_batch",lambda *a,**k:{
        "comments":[{"id":"first","message":"edited"},{"id":"new","message":"new"}],"next_cursor":"more"})
    assert ingestion_worker.process_one_page(engine,settings)
    with Session(engine) as db:
        job=db.get(CommentIngestionJob,wid)
        assert job.status=="completed" and job.coverage=="bounded" and job.next_cursor is None
        assert (job.comments_new,job.comments_changed)==(1,1)
        sync=db.get(PostSyncState,post_id)
        assert sync.last_success_at==old_success and sync.last_window_success_at
        absent=db.scalar(select(SocialComment).where(SocialComment.post_id==post_id,SocialComment.provider_comment_id=="absent"))
        assert absent.source_status=="available"
    configured=client.put(schedule_url,json={"enabled":True,"interval_minutes":15,"page_budget":2},headers=headers)
    assert configured.status_code==200,configured.text
    outsider,_=account()
    assert outsider.put(schedule_url,json={"enabled":True},headers=headers).status_code==404
    future=datetime.now(timezone.utc)+timedelta(minutes=16)
    assert enqueue_due(engine,settings,now=future)==1
    assert enqueue_due(engine,settings,now=future)==0
    with Session(engine) as db:
        queued=db.scalar(select(CommentIngestionJob).where(CommentIngestionJob.post_id==post_id,CommentIngestionJob.status=="pending"))
        assert queued.sync_mode=="window" and queued.page_budget==2
        sid=queued.id
    monkeypatch.setattr(ingestion_worker,"fetch_comment_batch",lambda *a,**k:{"comments":[],"next_cursor":"expired"})
    assert ingestion_worker.process_one_page(engine,settings)
    with Session(engine) as db:
        db.get(CommentIngestionJob,sid).available_at=datetime.now(timezone.utc)-timedelta(seconds=1)
        db.commit()
    def invalid(*a,**k):
        raise MetaAPIError("invalid continuation",400,cursor_rejected=True)
    monkeypatch.setattr(ingestion_worker,"fetch_comment_batch",invalid)
    assert ingestion_worker.process_one_page(engine,settings)
    with Session(engine) as db:
        job=db.get(CommentIngestionJob,sid)
        assert job.cursor_restarts==1 and job.next_cursor is None and job.pages_fetched==1 and job.status=="pending"
        job.available_at=datetime.now(timezone.utc)-timedelta(seconds=1)
        db.commit()
    monkeypatch.setattr(ingestion_worker,"fetch_comment_batch",lambda *a,**k:{"comments":[],"next_cursor":"more"})
    assert ingestion_worker.process_one_page(engine,settings)
    with Session(engine) as db:
        job=db.get(CommentIngestionJob,sid)
        assert job.coverage=="bounded" and job.pages_fetched==2
    assert client.delete("/facebook/connection",params={"connection_id":str(conn_id)},headers=headers).status_code==200
    with Session(engine) as db:
        assert not db.get(PostSyncSchedule,post_id).enabled
    client.close()
    outsider.close()


def test_d13_analysis_barrier_is_separate_from_preparation(monkeypatch):
    """Synthetic provider and terminal-stage fixtures; no AI or Meta calls."""
    from datetime import datetime, timedelta, timezone
    from sqlalchemy import text
    from app.batch_boundary import release_ready_batch
    settings=get_settings().model_copy(update={"comment_ingestion_enabled":True,
        "meta_gateway_enabled":True,"facebook_token_encryption_key":Fernet.generate_key().decode()})
    monkeypatch.setattr(ingestion,"get_settings",lambda:settings)
    client,workspace=account()
    conn_id,post_id=fixture_page(workspace,settings)
    engine=get_engine()
    with Session(engine) as db:
        job=CommentIngestionJob(workspace_id=workspace,connection_id=conn_id,post_id=post_id,
                                execution_kind="analysis",sync_mode="history",status="pending")
        db.add(job)
        db.flush()
        from app.run_state import register_synthetic_run
        register_synthetic_run(db,job,configuration_key="a"*64,budget_approved=True)
        db.commit()
        job_id=job.id
    calls=[]
    def provider(*args,**kwargs):
        cursor=args[4]
        calls.append(cursor)
        if cursor is None:
            return {"comments":[
                {"id":"a","message":"text"},
                {"id":"b","attachment":{"media_type":"image"}},
                {"id":"c","attachment":{"media_type":"gif"}},
                {"id":"d","message":"mixed","attachment":{"media_type":"video"}},
            ],"next_cursor":"second"}
        assert cursor=="second"
        return {"comments":[{"id":"e","message":"final"}],"next_cursor":None}
    monkeypatch.setattr(ingestion_worker,"fetch_comment_batch",provider)
    assert not ingestion_worker.process_one_page(engine,settings)  # production worker cannot claim analysis
    assert calls==[]
    assert ingestion_worker.process_one_page(engine,settings,allow_analysis=True)
    with Session(engine) as db:
        job=db.get(CommentIngestionJob,job_id)
        assert job.status=="awaiting_analysis" and job.pages_fetched==1 and job.next_cursor=="second"
        batch=db.execute(text("SELECT id,member_count FROM analysis_batches WHERE job_id=:j"),{"j":job_id}).one()
        assert batch.member_count==4
        lanes=db.execute(text("SELECT stage FROM analysis_batch_stages WHERE batch_id=:b"),{"b":batch.id}).scalars().all()
        assert sorted(lanes)==["fusion","gif","image","text","text","video"]
        batch_id=batch.id
    assert not ingestion_worker.process_one_page(engine,settings,allow_analysis=True)
    assert not release_ready_batch(engine,job_id)
    assert calls==[None]
    assert client.post("/ingestion/jobs",headers={"Origin":ORIGIN},json={"post_ids":[str(post_id)]}).status_code==409
    # Terminal member alone is insufficient: all stage outcomes must be terminal.
    with Session(engine) as db:
        db.execute(text("UPDATE analysis_batch_members SET outcome='analyzed' WHERE batch_id=:b"),{"b":batch_id})
        db.commit()
    assert not release_ready_batch(engine,job_id)
    with Session(engine) as db:
        db.execute(text("UPDATE analysis_batch_stages SET status='succeeded' WHERE batch_id=:b"),{"b":batch_id})
        db.commit()
    assert release_ready_batch(engine,job_id)
    assert not release_ready_batch(engine,job_id)  # idempotent barrier release
    with Session(engine) as db:
        job=db.get(CommentIngestionJob,job_id)
        assert job.status=="pending"
        job.available_at=datetime.now(timezone.utc)-timedelta(seconds=1)
        db.commit()
    assert ingestion_worker.process_one_page(engine,settings,allow_analysis=True)
    assert calls==[None,"second"]
    with Session(engine) as db:
        job=db.get(CommentIngestionJob,job_id)
        assert job.status=="awaiting_analysis" and job.next_cursor is None
        second=db.execute(text("SELECT id FROM analysis_batches WHERE job_id=:j AND page_number=2"),{"j":job_id}).scalar_one()
        db.execute(text("UPDATE analysis_batch_stages SET status='failed' WHERE batch_id=:b"),{"b":second})
        db.execute(text("UPDATE analysis_batch_members SET outcome='failed' WHERE batch_id=:b"),{"b":second})
        db.commit()
    assert release_ready_batch(engine,job_id)
    with Session(engine) as db:
        job=db.get(CommentIngestionJob,job_id)
        assert job.status=="failed" and job.analysis_partial and job.coverage=="incomplete"
    client.close()


def test_d13_disconnect_cancels_waiting_batch(monkeypatch):
    from sqlalchemy import text
    from app.batch_boundary import release_ready_batch
    settings=get_settings().model_copy(update={"comment_ingestion_enabled":True,
        "facebook_token_encryption_key":Fernet.generate_key().decode()})
    monkeypatch.setattr(ingestion,"get_settings",lambda:settings)
    client,workspace=account()
    conn_id,post_id=fixture_page(workspace,settings)
    engine=get_engine()
    with Session(engine) as db:
        job=CommentIngestionJob(workspace_id=workspace,connection_id=conn_id,post_id=post_id,
                               execution_kind="analysis",sync_mode="history",status="pending")
        db.add(job)
        db.flush()
        from app.run_state import register_synthetic_run
        register_synthetic_run(db,job,configuration_key="a"*64,budget_approved=True)
        db.commit()
        job_id=job.id
    monkeypatch.setattr(ingestion_worker,"fetch_comment_batch",lambda *a,**k:{"comments":[{"id":"a","message":"CI"}],"next_cursor":"next"})
    assert ingestion_worker.process_one_page(engine,settings,allow_analysis=True)
    assert client.delete("/facebook/connection",params={"connection_id":str(conn_id)},headers={"Origin":ORIGIN}).status_code==200
    assert not release_ready_batch(engine,job_id)
    with Session(engine) as db:
        assert db.get(CommentIngestionJob,job_id).status=="cancelled"
        assert db.execute(text("SELECT status FROM analysis_batches WHERE job_id=:j"),{"j":job_id}).scalar_one()=="cancelled"
    client.close()


def test_ss042_signed_inbox_and_hydration(monkeypatch):
    import hashlib, hmac, json
    from sqlalchemy import text
    from app import webhooks, webhook_worker
    from app.facebook_service import MetaAPIError
    settings=get_settings().model_copy(update={"comment_ingestion_enabled":True,
        "meta_gateway_enabled":True,"meta_webhook_enabled":True,"meta_webhook_verify_token":"v"*40,
        "facebook_app_secret":"ci-signing-secret","facebook_token_encryption_key":Fernet.generate_key().decode()})
    monkeypatch.setattr(webhooks,"get_settings",lambda:settings)
    client,workspace=account()
    conn_id,post_id=fixture_page(workspace,settings)
    engine=get_engine()
    page_id="123456"
    with Session(engine) as db:
        conn=db.get(SocialConnection,conn_id)
        conn.provider_account_id=page_id
        conn.granted_scopes=[*conn.granted_scopes,"pages_manage_metadata"]
        db.commit()
    url=f"/webhooks/posts/{post_id}/subscription"
    assert client.put(url,json={"enabled":True},headers={"Origin":"https://invalid.example"}).status_code==403
    assert client.put(url,json={"enabled":True},headers={"Origin":ORIGIN}).status_code==200
    outsider,_=account()
    assert outsider.put(url,json={"enabled":True},headers={"Origin":ORIGIN}).status_code==404
    assert client.get("/webhooks/meta",params={"hub.mode":"subscribe","hub.verify_token":"bad","hub.challenge":"123"}).status_code==403
    response=client.get("/webhooks/meta",params={"hub.mode":"subscribe","hub.verify_token":"v"*40,"hub.challenge":"123"})
    assert response.status_code==200 and response.text=="123"
    def event(verb,stamp=1797000000):
        return json.dumps({"object":"page","entry":[{"id":page_id,"time":stamp,"changes":[{"field":"feed",
            "value":{"item":"comment","verb":verb,"post_id":"123456_789012","comment_id":"123456_1","message":"not persisted"}}]}]}).encode()
    def send(body):
        signature="sha256="+hmac.new(settings.facebook_app_secret.encode(),body,hashlib.sha256).hexdigest()
        return client.post("/webhooks/meta",content=body,headers={"X-Hub-Signature-256":signature})
    body=event("add")
    assert client.post("/webhooks/meta",content=body).status_code==403
    assert send(body).status_code==200
    assert send(body).status_code==200
    with Session(engine) as db:
        assert db.execute(text("SELECT count(*) FROM webhook_events WHERE post_id=:p"),{"p":post_id}).scalar_one()==1
    monkeypatch.setattr(webhook_worker,"graph_get",lambda *a,**k:{"id":"123456_1","message":"hydrated first"})
    assert webhook_worker.process_one_event(engine,settings)
    assert send(event("edited",1797000001)).status_code==200
    monkeypatch.setattr(webhook_worker,"graph_get",lambda *a,**k:{"id":"123456_1","message":"hydrated edit"})
    assert webhook_worker.process_one_event(engine,settings)
    assert send(event("remove",1797000002)).status_code==200
    def unavailable(*a,**k):
        raise MetaAPIError("unavailable",400)
    monkeypatch.setattr(webhook_worker,"graph_get",unavailable)
    assert webhook_worker.process_one_event(engine,settings)
    with Session(engine) as db:
        row=db.scalar(select(SocialComment).where(SocialComment.post_id==post_id))
        assert row.comment_text=="hydrated edit" and row.current_version==2 and row.source_status=="available"
        assert db.execute(text("SELECT status FROM webhook_events WHERE post_id=:p AND verb='remove'"),{"p":post_id}).scalar_one()=="review"
        assert len(db.scalars(select(OutboxEvent).where(OutboxEvent.post_id==post_id)).all())==2
    # Owner diagnostics contain only bounded status metadata; signed events
    # cannot be copied, re-created, or replayed across tenants.
    events_url=f"/webhooks/posts/{post_id}/events"
    events=client.get(events_url).json()["events"]
    assert len(events)==3
    assert all("provider_comment_id" not in item and "event_key" not in item for item in events)
    assert client.get(events_url+"?limit=1").json()["events"]==events[:1]
    assert outsider.get(events_url).status_code==404
    removed=next(item for item in events if item["verb"]=="remove")
    completed=next(item for item in events if item["status"]=="completed")
    replay=f"{events_url}/{removed['id']}/replay"
    assert outsider.post(replay,headers={"Origin":ORIGIN}).status_code==404
    assert client.post(replay,headers={"Origin":"https://invalid.example"}).status_code==403
    assert client.post(f"{events_url}/{completed['id']}/replay",headers={"Origin":ORIGIN}).status_code==409
    assert client.post(replay,headers={"Origin":ORIGIN}).status_code==202
    assert client.post(replay,headers={"Origin":ORIGIN}).status_code==409
    # A late/old notification must hydrate current content, not resurrect the old message.
    monkeypatch.setattr(webhook_worker,"graph_get",lambda *a,**k:{"id":"123456_1","message":"hydrated edit"})
    assert webhook_worker.process_one_event(engine,settings)
    with Session(engine) as db:
        row=db.scalar(select(SocialComment).where(SocialComment.post_id==post_id))
        assert row.current_version==2 and row.source_status=="available"
        assert len(db.scalars(select(OutboxEvent).where(OutboxEvent.post_id==post_id)).all())==2
        assert db.execute(text("SELECT status FROM webhook_events WHERE id=:id"),{"id":UUID(removed["id"])}).scalar_one()=="completed"
    assert send(event("edit",1797000003)).status_code==200
    assert client.delete("/facebook/connection",params={"connection_id":str(conn_id)},headers={"Origin":ORIGIN}).status_code==200
    with Session(engine) as db:
        assert not db.execute(text("SELECT enabled FROM post_webhook_subscriptions WHERE post_id=:p"),{"p":post_id}).scalar_one()
        assert db.execute(text("SELECT count(*) FROM webhook_events WHERE post_id=:p AND status='cancelled'"),{"p":post_id}).scalar_one()==1
    assert send(event("add",1797000004)).status_code==200
    with Session(engine) as db:
        assert db.execute(text("SELECT count(*) FROM webhook_events WHERE post_id=:p"),{"p":post_id}).scalar_one()==4
    outsider.close()
    client.close()


def test_ss044_exact_version_capture_and_scoped_dedup(monkeypatch):
    import hashlib
    from contextlib import contextmanager
    from io import BytesIO
    from sqlalchemy import text
    from app.media_worker import process_one_media
    from app.media_cleanup import process_asset, process_due_page
    from app.media_storage import StorageError
    settings=get_settings().model_copy(update={"comment_ingestion_enabled":True,
        "media_storage_enabled":True,"media_s3_bucket":"private-ci","media_s3_access_key":"ci-access",
        "media_s3_secret_key":"ci-secret","media_s3_endpoint":"https://storage.invalid",
        "facebook_token_encryption_key":Fernet.generate_key().decode()})
    monkeypatch.setattr(ingestion,"get_settings",lambda:settings)
    client,workspace=account()
    conn_id,post_id=fixture_page(workspace,settings)
    engine=get_engine()
    with Session(engine) as db:
        db.get(SocialConnection,conn_id).retention_days=7
        db.commit()
    def record(cid,kind):
        return {"id":cid,"attachment":{"media_type":kind,"source_url":"https://scontent.fbcdn.net/"+cid}}
    rows=[record("one","image"),record("two","image"),record("three","gif"),record("four","video"),{"id":"five","message":"text"}]
    monkeypatch.setattr(ingestion_worker,"fetch_comment_batch",lambda *a,**k:{"comments":rows,"next_cursor":None})
    assert client.post("/ingestion/jobs",json={"post_ids":[str(post_id)]},headers={"Origin":ORIGIN}).status_code==202
    assert ingestion_worker.process_one_page(engine,settings)
    with Session(engine) as db:
        assert db.execute(text("SELECT count(*) FROM comment_media WHERE post_id=:p AND capture_status='pending'"),{"p":post_id}).scalar_one()==4
    assert not process_one_media(engine,settings.model_copy(update={"media_storage_enabled":False}))
    payloads={"image":(b"\xff\xd8\xffexample","image/jpeg"),"gif":(b"GIF89aexample","image/gif"),"video":(b"1234ftypmp42","video/mp4")}
    @contextmanager
    def download(url,kind):
        payload,mime=payloads[kind]
        yield BytesIO(payload),hashlib.sha256(payload).hexdigest(),len(payload),mime
    class MemoryStore:
        objects={}
        def __init__(self,settings): pass
        def put_verified(self,key,source,sha,size,mime):
            value=source.read()
            assert hashlib.sha256(value).hexdigest()==sha and len(value)==size
            self.objects.setdefault(key,value)
            assert self.objects[key]==value
        def delete_verified(self,key,sha,size,mime):
            if key in self.objects:
                assert hashlib.sha256(self.objects[key]).hexdigest()==sha and len(self.objects[key])==size
                del self.objects[key]
    for _ in range(4):
        assert process_one_media(engine,settings,storage_factory=MemoryStore,downloader=download)
    with Session(engine) as db:
        assert db.execute(text("SELECT count(*) FROM comment_media WHERE post_id=:p AND capture_status='ready' AND content_version=1"),{"p":post_id}).scalar_one()==4
        assert db.execute(text("SELECT count(*) FROM media_assets WHERE connection_id=:c AND status='ready'"),{"c":conn_id}).scalar_one()==3
    assert len(MemoryStore.objects)==3
    # A read-only owner inventory never recommends a shared object for
    # review while one occurrence remains live or a derivative is retained.
    url=f"/lifecycle/connections/{conn_id}/media-retention"
    outsider,_=account()
    assert outsider.get(url).status_code==404
    outsider.close()
    with Session(engine) as db:
        assets={row["mime_type"]:row["id"] for row in db.execute(text(
            "SELECT id,mime_type FROM media_assets WHERE connection_id=:c"),{"c":conn_id}).mappings()}
        db.execute(text("UPDATE media_assets SET created_at=now()-interval '8 days' WHERE connection_id=:c"),{"c":conn_id})
        db.execute(text("""UPDATE comment_media SET retention_until=now()-interval '1 day'
            WHERE id IN (SELECT id FROM comment_media WHERE asset_id=:a ORDER BY id LIMIT 1)"""),{"a":assets["image/jpeg"]})
        db.execute(text("UPDATE comment_media SET retention_until=now()-interval '1 day' WHERE asset_id IN (:gif,:video)"),
                   {"gif":assets["image/gif"],"video":assets["video/mp4"]})
        db.execute(text("""INSERT INTO media_derivatives(asset_id,workspace_id,connection_id,kind,processor_version,
            parameters_hash,storage_key,sha256_hex,file_size_bytes)
            VALUES (:a,:w,:c,'thumbnail','ci','aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
            :key,'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb',1)"""),
            {"a":assets["image/gif"],"w":workspace,"c":conn_id,"key":"synthetic-derivative-"+str(conn_id)})
        db.commit()
    result=client.get(url).json()
    assert result["automatic_purge"] is False and result["deletion_performed"] is False
    reasons={item["id"]:item["review_reason"] for item in result["assets"]}
    assert reasons=={str(assets["image/jpeg"]):"live_or_inflight_reference",
                     str(assets["image/gif"]):"dependent_data",str(assets["video/mp4"]):"operator_review"}
    assert all("storage_key" not in item and "sha256_hex" not in item for item in result["assets"])
    page=client.get(url+"?limit=1").json()
    assert page["has_more"] and page["next_after_id"]
    following=client.get(url+"?limit=2&after_id="+page["next_after_id"]).json()
    assert not following["has_more"] and len(following["assets"])==2
    assert page["assets"]+following["assets"]==result["assets"]
    assert client.get(url+"?limit=101").status_code==422
    with Session(engine) as db:
        db.get(SocialConnection,conn_id).retention_days=None
        db.commit()
    assert all(item["review_reason"]=="policy_not_set" for item in client.get(url).json()["assets"])
    with Session(engine) as db:
        db.get(SocialConnection,conn_id).retention_days=7
        db.commit()
    assert len(MemoryStore.objects)==3  # inventory performs no storage mutations
    cleanup=settings.model_copy(update={"media_cleanup_enabled":True})
    video_asset=assets["video/mp4"]
    assert process_asset(engine,settings,workspace,conn_id,video_asset,storage_factory=MemoryStore)=="disabled"
    assert process_asset(engine,cleanup,uuid4(),conn_id,video_asset,storage_factory=MemoryStore)=="blocked"
    assert process_asset(engine,cleanup,workspace,conn_id,assets["image/jpeg"],storage_factory=MemoryStore)=="blocked"
    assert process_asset(engine,cleanup,workspace,conn_id,assets["image/gif"],storage_factory=MemoryStore)=="blocked"
    with Session(engine) as db:
        old_key=db.execute(text("SELECT storage_key FROM media_assets WHERE id=:id"),{"id":video_asset}).scalar_one()
        old_media=db.execute(text("SELECT id FROM comment_media WHERE asset_id=:id"),{"id":video_asset}).scalar_one()
    class UnavailableStore(MemoryStore):
        def delete_verified(self,*args):
            raise StorageError("synthetic unavailable")
    assert process_asset(engine,cleanup,workspace,conn_id,video_asset,storage_factory=UnavailableStore)=="retry"
    assert old_key in MemoryStore.objects
    assert client.get(f"/media/{old_media}/content").status_code==404
    with Session(engine) as db:
        state=db.execute(text("SELECT status,cleanup_error FROM media_assets WHERE id=:id"),{"id":video_asset}).one()
        assert state.status=="retiring" and state.cleanup_error
        assert db.execute(text("SELECT capture_status FROM comment_media WHERE id=:id"),{"id":old_media}).scalar_one()=="expired"
        db.execute(text("UPDATE media_assets SET cleanup_due_at=now()-interval '1 second' WHERE id=:id"),{"id":video_asset})
        db.commit()
    assert process_asset(engine,cleanup,workspace,conn_id,video_asset,storage_factory=MemoryStore)=="retired"
    assert old_key not in MemoryStore.objects
    assert process_asset(engine,cleanup,workspace,conn_id,video_asset,storage_factory=MemoryStore)=="not_due"
    # Same bytes on a different occurrence use a new immutable generation.
    rows.append(record("six","video"))
    assert client.post("/ingestion/jobs",json={"post_ids":[str(post_id)]},headers={"Origin":ORIGIN}).status_code==202
    assert ingestion_worker.process_one_page(engine,settings)
    assert process_one_media(engine,settings,storage_factory=MemoryStore,downloader=download)
    with Session(engine) as db:
        generations=db.execute(text("SELECT id,storage_key,status FROM media_assets WHERE connection_id=:c AND mime_type='video/mp4'"),
                               {"c":conn_id}).mappings().all()
        assert len(generations)==2
        active=next(row for row in generations if row["status"]=="ready")
        assert active["id"]!=video_asset and active["storage_key"]!=old_key
        assert active["storage_key"] in MemoryStore.objects
        # A delayed upload to the old generation is removed by tombstone reconciliation,
        # without touching the new generation.
        MemoryStore.objects[old_key]=payloads["video"][0]
        db.execute(text("UPDATE media_assets SET cleanup_due_at=now()-interval '1 second' WHERE id=:id"),{"id":video_asset})
        db.commit()
    # Scan at most two candidates per call and advance an opaque asset cursor.
    totals={}
    after=None
    for _ in range(3):
        result=process_due_page(engine,cleanup,workspace,conn_id,after=after,limit=2,storage_factory=MemoryStore)
        assert result["status"]=="scanned" and sum(result["counts"].values())<=2
        for outcome,count in result["counts"].items():
            totals[outcome]=totals.get(outcome,0)+count
        if not result["has_more"]:
            break
        after=UUID(result["next_after_id"])
    assert totals=={"retired":1,"blocked":3}
    assert old_key not in MemoryStore.objects and active["storage_key"] in MemoryStore.objects
    assert len(MemoryStore.objects)==3
    # A direct new dependency cannot attach itself to the retired generation.
    from sqlalchemy.exc import IntegrityError
    with Session(engine) as db:
        with pytest.raises(IntegrityError):
            db.execute(text("""INSERT INTO media_derivatives(asset_id,workspace_id,connection_id,kind,processor_version,
                parameters_hash,storage_key,sha256_hex,file_size_bytes)
                VALUES (:a,:w,:c,'thumbnail','ci','aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
                :key,'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb',1)"""),
                {"a":video_asset,"w":workspace,"c":conn_id,"key":"must-not-attach-"+str(conn_id)})
        db.rollback()


    # Re-observation never creates a duplicate occurrence.
    assert client.post("/ingestion/jobs",json={"post_ids":[str(post_id)]},headers={"Origin":ORIGIN}).status_code==202
    assert ingestion_worker.process_one_page(engine,settings)
    with Session(engine) as db:
        assert db.execute(text("SELECT count(*) FROM comment_media WHERE post_id=:p"),{"p":post_id}).scalar_one()==5
    assert client.delete("/facebook/connection",params={"connection_id":str(conn_id)},headers={"Origin":ORIGIN}).status_code==200
    assert not process_one_media(engine,settings,storage_factory=MemoryStore,downloader=download)
    client.close()


def test_ss045_private_playback_is_scoped_and_current(monkeypatch):
    import hashlib
    from datetime import datetime,timedelta,timezone
    from io import BytesIO
    from sqlalchemy import text
    from app import stored_media
    from app.media_storage import object_key
    settings=get_settings().model_copy(update={"comment_ingestion_enabled":True,
        "media_storage_enabled":True,"media_s3_bucket":"private-ci","media_s3_access_key":"ci-access",
        "media_s3_secret_key":"ci-secret","facebook_token_encryption_key":Fernet.generate_key().decode()})
    monkeypatch.setattr(ingestion,"get_settings",lambda:settings)
    monkeypatch.setattr(stored_media,"get_settings",lambda:settings)
    client,workspace=account()
    conn_id,post_id=fixture_page(workspace,settings)
    engine=get_engine()
    source={"id":"vid","attachment":{"media_type":"video","source_url":"https://scontent.fbcdn.net/video.mp4"}}
    monkeypatch.setattr(ingestion_worker,"fetch_comment_batch",lambda *a,**k:{"comments":[source],"next_cursor":None})
    assert client.post("/ingestion/jobs",json={"post_ids":[str(post_id)]},headers={"Origin":ORIGIN}).status_code==202
    assert ingestion_worker.process_one_page(engine,settings)
    payload=b"1234ftypmp42"
    sha=hashlib.sha256(payload).hexdigest()
    key=object_key(workspace,conn_id,sha)
    with Session(engine) as db:
        asset=db.execute(text("""INSERT INTO media_assets(workspace_id,connection_id,sha256_hex,storage_key,mime_type,file_size_bytes,status,ready_at)
          VALUES(:w,:c,:sha,:key,'video/mp4',:size,'ready',now()) RETURNING id"""),
          {"w":workspace,"c":conn_id,"sha":sha,"key":key,"size":len(payload)}).scalar_one()
        media=db.execute(text("""UPDATE comment_media SET asset_id=:a,storage_key=:key,sha256_hex=:sha,mime_type='video/mp4',
          file_size_bytes=:size,capture_status='ready',captured_at=now(),retention_until=now()+interval '1 day'
          WHERE post_id=:p RETURNING id"""),{"a":asset,"key":key,"sha":sha,"size":len(payload),"p":post_id}).scalar_one()
        db.commit()
    calls=[]
    class FakeStore:
        def __init__(self,settings): pass
        def open_verified(self,k,h,size,mime,selection):
            assert (k,h,size,mime)==(key,sha,len(payload),"video/mp4")
            calls.append(selection)
            return BytesIO(payload if selection is None else payload[selection[0]:selection[1]+1])
    monkeypatch.setattr(stored_media,"PrivateStorage",FakeStore)
    saved=client.get(f"/ingestion/posts/{post_id}/comments").json()["comments"][0]["attachment"]
    path=f"/media/{media}/content"
    assert saved["stored_media"] and saved["playback_url"]=="/api"+path and saved["preview_url"] is None
    full=client.get(path)
    assert full.status_code==200 and full.content==payload
    partial=client.get(path,headers={"Range":"bytes=1-3"})
    assert partial.status_code==206 and partial.content==payload[1:4] and partial.headers["content-range"]==f"bytes 1-3/{len(payload)}"
    assert client.get(path,headers={"Range":"bytes=99-"}).status_code==416
    outsider,_=account()
    assert outsider.get(path).status_code==404
    assert calls==[None,(1,3)]
    with Session(engine) as db:
        db.execute(text("UPDATE comment_media SET retention_until=now()-interval '1 day' WHERE id=:id"),{"id":media})
        db.commit()
    assert client.get(path).status_code==404
    # An expired stored object never falls back to a temporary Meta source.
    expired=client.get(f"/ingestion/posts/{post_id}/comments").json()["comments"][0]["attachment"]
    assert expired["source_url"] is None and expired["capture_status"]=="unavailable"
    client.close()
    outsider.close()


def test_ss046_outbox_dispatch_leases_and_retry(monkeypatch):
    from sqlalchemy import text
    from app.processing_queue import dispatch_outbox,claim_task,renew_task,settle_task
    settings=get_settings().model_copy(update={"comment_ingestion_enabled":True,
        "facebook_token_encryption_key":Fernet.generate_key().decode()})
    monkeypatch.setattr(ingestion,"get_settings",lambda:settings)
    client,workspace=account()
    conn_id,post_id=fixture_page(workspace,settings)
    engine=get_engine()
    monkeypatch.setattr(ingestion_worker,"fetch_comment_batch",lambda *a,**k:{"comments":[{"id":"one","message":"text"}],"next_cursor":None})
    assert client.post("/ingestion/jobs",json={"post_ids":[str(post_id)]},headers={"Origin":ORIGIN}).status_code==202
    assert ingestion_worker.process_one_page(engine,settings)
    assert dispatch_outbox(engine,workspace_id=workspace)==1
    assert dispatch_outbox(engine,workspace_id=workspace)==0
    with Session(engine) as db:
        assert db.execute(text("SELECT count(*) FROM processing_tasks WHERE workspace_id=:w"),{"w":workspace}).scalar_one()==1
        assert db.execute(text("SELECT count(*) FROM outbox_events WHERE workspace_id=:w AND dispatched_at IS NOT NULL"),{"w":workspace}).scalar_one()==1
    assert claim_task(engine,"image",workspace_id=workspace) is None
    first=claim_task(engine,"route",workspace_id=workspace)
    assert first and renew_task(engine,first["id"],first["lease_owner"])
    with Session(engine) as db:
        lease=db.execute(text("""SELECT lease_until>now() AS live,
            lease_until<=now()+interval '121 seconds' AS bounded
            FROM processing_tasks WHERE id=:id"""),{"id":first["id"]}).one()
        assert lease.live and lease.bounded
    assert claim_task(engine,"route",workspace_id=workspace) is None
    with Session(engine) as db:
        db.execute(text("UPDATE processing_tasks SET lease_until=now()-interval '1 second' WHERE id=:id"),{"id":first["id"]})
        db.commit()
    second=claim_task(engine,"route",workspace_id=workspace)
    assert second["id"]==first["id"] and second["lease_owner"]!=first["lease_owner"]
    assert not settle_task(engine,first["id"],first["lease_owner"],success=True)
    assert settle_task(engine,second["id"],second["lease_owner"],success=False)
    with Session(engine) as db:
        row=db.execute(text("SELECT status,lease_owner FROM processing_tasks WHERE id=:id"),{"id":first["id"]}).one()
        assert row.status=="retry" and row.lease_owner is None
        db.execute(text("UPDATE processing_tasks SET available_at=now()-interval '1 second',attempts=4 WHERE id=:id"),{"id":first["id"]})
        db.commit()
    third=claim_task(engine,"route",workspace_id=workspace)
    assert third["attempts"]==5
    assert settle_task(engine,third["id"],third["lease_owner"],success=False)
    with Session(engine) as db:
        assert db.execute(text("SELECT status FROM processing_tasks WHERE id=:id"),{"id":third["id"]}).scalar_one()=="dead"
    assert claim_task(engine,"route",workspace_id=workspace) is None
    client.close()


def test_ss046_modality_pools_and_fusion_gate(monkeypatch):
    from sqlalchemy import text
    from app.processing_queue import claim_task,settle_task
    from app.batch_boundary import release_ready_batch
    settings=get_settings().model_copy(update={"comment_ingestion_enabled":True,
        "facebook_token_encryption_key":Fernet.generate_key().decode()})
    monkeypatch.setattr(ingestion,"get_settings",lambda:settings)
    client,workspace=account()
    conn_id,post_id=fixture_page(workspace,settings)
    engine=get_engine()
    with Session(engine) as db:
        job=CommentIngestionJob(workspace_id=workspace,connection_id=conn_id,post_id=post_id,
                               execution_kind="analysis",sync_mode="history",status="pending")
        db.add(job)
        db.flush()
        from app.run_state import register_synthetic_run
        register_synthetic_run(db,job,configuration_key="a"*64,budget_approved=True)
        db.commit()
        job_id=job.id
    monkeypatch.setattr(ingestion_worker,"fetch_comment_batch",lambda *a,**k:{"comments":[
        {"id":"one","message":"text with video","attachment":{"media_type":"video"}}],"next_cursor":None})
    assert ingestion_worker.process_one_page(engine,settings,allow_analysis=True)
    assert claim_task(engine,"fusion",workspace_id=workspace) is None
    first=claim_task(engine,"text",workspace_id=workspace)
    video=claim_task(engine,"video",workspace_id=workspace)
    assert first and video and first["batch_id"]==video["batch_id"]
    with pytest.raises(ValueError,match="writer"):
        settle_task(engine,first["id"],first["lease_owner"],success=True)
    def synthetic_writer(db,task):
        db.execute(text("""UPDATE analysis_batch_stages SET status='succeeded' WHERE batch_id=:batch_id
            AND comment_id=:comment_id AND content_version=:content_version AND stage=:pool"""),task)
    assert settle_task(engine,first["id"],first["lease_owner"],success=True,writer=synthetic_writer)
    assert claim_task(engine,"fusion",workspace_id=workspace) is None
    assert settle_task(engine,video["id"],video["lease_owner"],success=True,writer=synthetic_writer)
    fusion=claim_task(engine,"fusion",workspace_id=workspace)
    assert fusion
    assert settle_task(engine,fusion["id"],fusion["lease_owner"],success=True,writer=synthetic_writer)
    # Stage completion is not a fabricated member result.
    assert not release_ready_batch(engine,job_id)
    assert client.delete("/facebook/connection",params={"connection_id":str(conn_id)},headers={"Origin":ORIGIN}).status_code==200
    client.close()


def test_ss050_5302_comments_54_sequential_batches(monkeypatch):
    from sqlalchemy import text
    from app.run_state import register_synthetic_run
    from app.run_orchestrator import reconcile_run
    settings=get_settings().model_copy(update={"comment_ingestion_enabled":True,
        "facebook_token_encryption_key":Fernet.generate_key().decode()})
    monkeypatch.setattr(ingestion,"get_settings",lambda:settings)
    client,workspace=account()
    conn,post=fixture_page(workspace,settings)
    engine=get_engine()
    with Session(engine) as db:
        job=CommentIngestionJob(workspace_id=workspace,connection_id=conn,post_id=post,
            execution_kind="analysis",sync_mode="history",status="pending")
        db.add(job);db.flush()
        register_synthetic_run(db,job,configuration_key="b"*64,budget_approved=True)
        jid=job.id;db.commit()
    calls=[]
    def fetch(http,settings,post,token,after,**kwargs):
        offset=int(after or 0)
        calls.append(offset)
        end=min(offset+100,5302)
        return {"comments":[{"id":f"test-{i}","message":"synthetic text"} for i in range(offset,end)],
                "next_cursor":str(end) if end<5302 else None}
    monkeypatch.setattr(ingestion_worker,"fetch_comment_batch",fetch)
    for i in range(54):
        assert ingestion_worker.process_one_page(engine,settings,allow_analysis=True)
        assert not ingestion_worker.process_one_page(engine,settings,allow_analysis=True)
        with Session(engine) as db:
            batch=db.execute(text("SELECT id,member_count FROM analysis_batches WHERE job_id=:j AND status='open'"),{"j":jid}).one()
            assert batch.member_count==(2 if i==53 else 100)
            # Bulk synthetic terminal receipts avoid 5,302 separate model-like transactions.
            db.execute(text("""INSERT INTO analysis_stage_receipts(batch_id,comment_id,content_version,stage,adapter_kind,outcome)
              SELECT batch_id,comment_id,content_version,stage,'synthetic','succeeded' FROM analysis_batch_stages WHERE batch_id=:b"""),{"b":batch.id})
            db.execute(text("UPDATE analysis_batch_stages SET status='succeeded' WHERE batch_id=:b"),{"b":batch.id})
            db.execute(text("UPDATE processing_tasks SET status='completed',finished_at=now() WHERE batch_id=:b"),{"b":batch.id})
            db.commit()
        assert reconcile_run(engine,jid)==1
        with Session(engine) as db:
            db.execute(text("UPDATE comment_ingestion_jobs SET available_at=now()-interval '1 second' WHERE id=:j"),{"j":jid});db.commit()
    assert calls==list(range(0,5302,100))
    with Session(engine) as db:
        job=db.get(CommentIngestionJob,jid)
        assert job.status=="completed" and job.pages_fetched==54 and job.comments_fetched==5302
        assert db.execute(text("SELECT count(*) FROM analysis_run_current WHERE job_id=:j AND outcome='analyzed'"),{"j":jid}).scalar_one()==5302
        assert db.execute(text("SELECT total FROM analysis_run_statistics WHERE job_id=:j AND outcome='analyzed'"),{"j":jid}).scalar_one()==5302
        assert db.execute(text("SELECT history_closed FROM analysis_runs WHERE job_id=:j"),{"j":jid}).scalar_one()==54
        assert db.execute(text("SELECT sum(total) FROM post_statistics WHERE post_id=:p"),{"p":post}).scalar_one()==5302
        assert db.execute(text("SELECT count(*) FROM analysis_batches WHERE job_id=:j AND status='closed'"),{"j":jid}).scalar_one()==54
    client.close()


def test_ss050_fresh_supersession_pause_budget_and_reuse(monkeypatch):
    import hashlib,hmac,json
    from sqlalchemy import text
    from app import webhooks,webhook_worker
    from app.run_state import register_synthetic_run,control_run
    from app.run_orchestrator import route_fresh_batch,reconcile_run,process_synthetic_stage
    from app.processing_queue import claim_task,settle_task,dispatch_outbox
    settings=get_settings().model_copy(update={"comment_ingestion_enabled":True,"meta_gateway_enabled":True,
        "meta_webhook_enabled":True,"meta_webhook_verify_token":"v"*40,"facebook_app_secret":"ci-secret",
        "facebook_token_encryption_key":Fernet.generate_key().decode()})
    monkeypatch.setattr(ingestion,"get_settings",lambda:settings)
    monkeypatch.setattr(webhooks,"get_settings",lambda:settings)
    client,workspace=account()
    conn,post=fixture_page(workspace,settings)
    engine=get_engine()
    with Session(engine) as db:
        c=db.get(SocialConnection,conn);c.provider_account_id="123456"
        c.granted_scopes=[*c.granted_scopes,"pages_manage_metadata"]
        db.commit()
    assert client.put(f"/webhooks/posts/{post}/subscription",json={"enabled":True},headers={"Origin":ORIGIN}).status_code==200
    with Session(engine) as db:
        job=CommentIngestionJob(workspace_id=workspace,connection_id=conn,post_id=post,
            execution_kind="analysis",sync_mode="history",status="pending")
        db.add(job);db.flush()
        register_synthetic_run(db,job,configuration_key="c"*64,monitor_enabled=True)
        jid=job.id;db.commit()
    calls=[]
    def fetch(http,settings,post,token,after,**kwargs):
        calls.append(after)
        if after is None:
            return {"comments":[{"id":"123456_1","message":"old"},{"id":"123456_2","message":"mixed","attachment":{"media_type":"gif"}}],"next_cursor":"second"}
        return {"comments":[{"id":"123456_1","message":"edited"},{"id":"123456_3","message":"fresh"}],"next_cursor":None}
    monkeypatch.setattr(ingestion_worker,"fetch_comment_batch",fetch)
    assert not ingestion_worker.process_one_page(engine,settings,allow_analysis=True)
    assert control_run(engine,jid,"approve_test_budget")
    assert ingestion_worker.process_one_page(engine,settings,allow_analysis=True)
    with Session(engine) as db:
        old=db.scalar(select(SocialComment).where(SocialComment.post_id==post,SocialComment.provider_comment_id=="123456_1"))
        old_id=old.id
        db.execute(text("UPDATE processing_tasks SET available_at=now()-interval '1 hour' WHERE comment_id=:c"),{"c":old_id});db.commit()
    leased=claim_task(engine,"text",workspace_id=workspace)
    assert leased["comment_id"]==old_id
    assert control_run(engine,jid,"pause")
    assert claim_task(engine,"gif",workspace_id=workspace) is None
    assert reconcile_run(engine,jid)==0
    assert control_run(engine,jid,"resume")
    for number,message,verb in [(1,"edited","edited"),(3,"fresh","add")]:
        body=json.dumps({"object":"page","entry":[{"id":"123456","time":1797000000+number,"changes":[{"field":"feed","value":{
            "item":"comment","verb":verb,"post_id":"123456_789012","comment_id":f"123456_{number}"}}]}]}).encode()
        sig="sha256="+hmac.new(settings.facebook_app_secret.encode(),body,hashlib.sha256).hexdigest()
        assert client.post("/webhooks/meta",content=body,headers={"X-Hub-Signature-256":sig}).status_code==200
        monkeypatch.setattr(webhook_worker,"graph_get",lambda *a,**k:{"id":f"123456_{number}","message":message})
        assert not webhook_worker.process_one_event(engine,settings)
        assert webhook_worker.process_one_event(engine,settings,allow_analysis=True)
    assert dispatch_outbox(engine,workspace_id=workspace)==4
    assert route_fresh_batch(engine,jid)==2
    assert route_fresh_batch(engine,jid)==0
    def forbidden(*args):
        raise AssertionError("stale write")
    assert settle_task(engine,leased["id"],leased["lease_owner"],success=True,writer=forbidden)
    assert not ingestion_worker.process_one_page(engine,settings,allow_analysis=True)
    for pool in ("text","gif","fusion"):
        while process_synthetic_stage(engine,pool,lambda pool,snapshot:"succeeded",workspace_id=workspace):
            pass
    reconcile_run(engine,jid)
    with Session(engine) as db:
        assert db.execute(text("SELECT count(*) FROM analysis_batches WHERE job_id=:j AND status='open'"),{"j":jid}).scalar_one()==0
        assert db.execute(text("SELECT content_version FROM analysis_run_current WHERE job_id=:j AND comment_id=:c"),{"j":jid,"c":old_id}).scalar_one()==2
        db.execute(text("UPDATE comment_ingestion_jobs SET available_at=now()-interval '1 second' WHERE id=:j"),{"j":jid});db.commit()
    assert control_run(engine,jid,"block_budget")
    assert not ingestion_worker.process_one_page(engine,settings,allow_analysis=True)
    assert control_run(engine,jid,"approve_test_budget")
    assert ingestion_worker.process_one_page(engine,settings,allow_analysis=True)
    reconcile_run(engine,jid)
    with Session(engine) as db:
        assert db.get(CommentIngestionJob,jid).status=="completed"
        assert db.execute(text("SELECT count(*) FROM analysis_run_current WHERE job_id=:j AND outcome IN ('analyzed','reused')"),{"j":jid}).scalar_one()==3
        assert db.execute(text("SELECT count(*) FROM analysis_batch_members m JOIN analysis_batches b ON b.id=m.batch_id WHERE b.job_id=:j AND m.outcome='superseded'"),{"j":jid}).scalar_one()==1
        assert db.execute(text("SELECT count(*) FROM analysis_batch_members m JOIN analysis_batches b ON b.id=m.batch_id WHERE b.job_id=:j AND m.outcome='reused'"),{"j":jid}).scalar_one()==2
    assert calls==[None,"second"]
    assert control_run(engine,jid,"stop")
    client.close()


def test_ss048_saved_counts_version_updates_and_tenant_scope(monkeypatch):
    from sqlalchemy import text
    settings=get_settings().model_copy(update={"comment_ingestion_enabled":True,
        "facebook_token_encryption_key":Fernet.generate_key().decode()})
    monkeypatch.setattr(ingestion,"get_settings",lambda:settings)
    client,w=account()
    c,p=fixture_page(w,settings)
    engine=get_engine()
    with Session(engine) as db:
        db.get(SocialPost,p).comment_count=999
        db.commit()
    def ingest(rows):
        monkeypatch.setattr(ingestion_worker,"fetch_comment_batch",lambda *a,**k:{"comments":rows,"next_cursor":None})
        assert client.post("/ingestion/jobs",json={"post_ids":[str(p)]},headers={"Origin":ORIGIN}).status_code==202
        assert ingestion_worker.process_one_page(engine,settings)
    def progress():
        response=client.get("/ingestion/posts/status",params={"post_ids":str(p)})
        assert response.status_code==200
        return response.json()["posts"][0]["progress"]
    ingest([{"id":"one","message":"text"},{"id":"two","attachment":{"media_type":"image"}}])
    first=progress()
    assert first["saved_unique"]==2 and first["versioned_unique"]==2 and first["provider_reported"]==999
    assert first["by_type"]["text"]==first["by_type"]["image"]==1 and first["analysis"] is None
    ingest([{"id":"one","message":"edited"},{"id":"two","message":"added text","attachment":{"media_type":"image"}}])
    second=progress()
    assert second["saved_unique"]==2 and second["by_type"]["mixed"]==1 and second["by_type"]["image"]==0
    other,_=account()
    assert other.get("/ingestion/posts/status",params={"post_ids":str(p)}).status_code==404
    with Session(engine) as db:
        row=db.scalar(select(SocialComment).where(SocialComment.post_id==p,SocialComment.provider_comment_id=="one"))
        row.source_status="unavailable"
        db.commit()
    assert progress()["available_unique"]==1
    client.close();other.close()


def test_ss011_expired_lease_rollback_and_token_rotation(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from sqlalchemy import text
    settings=get_settings().model_copy(update={"comment_ingestion_enabled":True,
        "facebook_token_encryption_key":Fernet.generate_key().decode()})
    monkeypatch.setattr(ingestion,"get_settings",lambda:settings)
    client,w=account()
    c,p=fixture_page(w,settings)
    engine=get_engine()
    response=client.post("/ingestion/jobs",json={"post_ids":[str(p)]},headers={"Origin":ORIGIN})
    jid=UUID(response.json()["jobs"][0]["id"])
    with Session(engine) as db:
        db.execute(text("UPDATE comment_ingestion_jobs SET available_at=now()-interval '1 day' WHERE id=:j"),{"j":jid})
        credential=db.get(SocialConnection,c).encrypted_token
        db.commit()
    barrier=Barrier(2)
    def claim():
        barrier.wait(timeout=10)
        return ingestion_worker._claim_job(engine)
    with ThreadPoolExecutor(max_workers=2) as pool:
        claims=list(pool.map(lambda _:claim(),range(2)))
    matches=[x for x in claims if x and x[0]==jid]
    assert len(matches)==1
    _,first=matches[0]
    page={"comments":[{"id":"fault-1","message":"first","attachment":{"media_type":"image"}}],"next_cursor":"next"}
    original=ingestion_worker.persist_page
    def crash(db,job,comments,now):
        original(db,job,comments,now)
        raise RuntimeError("injected failure after persistence before checkpoint")
    monkeypatch.setattr(ingestion_worker,"persist_page",crash)
    with pytest.raises(RuntimeError,match="injected failure"):
        ingestion_worker._commit_page(engine,jid,first,page,credential)
    monkeypatch.setattr(ingestion_worker,"persist_page",original)
    with Session(engine) as db:
        assert db.get(CommentIngestionJob,jid).pages_fetched==0
        for table in ("social_comments","comment_versions","outbox_events","comment_media","post_statistics"):
            assert db.execute(text(f"SELECT count(*) FROM {table} WHERE post_id=:p"),{"p":p}).scalar_one()==0
        db.execute(text("UPDATE comment_ingestion_jobs SET lease_until=now()-interval '1 second' WHERE id=:j"),{"j":jid})
        db.commit()
    # Expiry alone fences a worker, even before anyone reclaims its lease.
    ingestion_worker._commit_page(engine,jid,first,page,credential)
    with Session(engine) as db:
        assert db.get(CommentIngestionJob,jid).pages_fetched==0
    second=ingestion_worker._claim_job(engine)
    assert second[0]==jid and second[1]!=first
    ingestion_worker._commit_page(engine,jid,first,page,credential)
    ingestion_worker._commit_page(engine,jid,second[1],page,credential)
    with Session(engine) as db:
        assert db.get(CommentIngestionJob,jid).pages_fetched==1
        assert db.execute(text("SELECT sum(total) FROM post_statistics WHERE post_id=:p"),{"p":p}).scalar_one()==1
        db.execute(text("UPDATE comment_ingestion_jobs SET available_at=now()-interval '1 second' WHERE id=:j"),{"j":jid})
        db.commit()
    third=ingestion_worker._claim_job(engine)
    assert third[0]==jid
    with Session(engine) as db:
        db.get(SocialConnection,c).encrypted_token=encrypt_page_token("rotated-ci-only",settings)
        db.commit()
    ingestion_worker._commit_page(engine,jid,third[1],{"comments":[{"id":"fault-2","message":"stale response"}],"next_cursor":None},credential)
    with Session(engine) as db:
        assert db.get(CommentIngestionJob,jid).status=="cancelled"
        assert db.execute(text("SELECT count(*) FROM social_comments WHERE post_id=:p"),{"p":p}).scalar_one()==1
    client.close()


def test_ss011_pause_during_fetch_preserves_cursor(monkeypatch):
    from sqlalchemy import text
    from app.run_state import register_synthetic_run,control_run
    settings=get_settings().model_copy(update={"comment_ingestion_enabled":True,
        "facebook_token_encryption_key":Fernet.generate_key().decode()})
    client,w=account();c,p=fixture_page(w,settings);engine=get_engine()
    with Session(engine) as db:
        job=CommentIngestionJob(workspace_id=w,connection_id=c,post_id=p,execution_kind="analysis",sync_mode="history",status="pending")
        db.add(job);db.flush()
        register_synthetic_run(db,job,configuration_key="e"*64,budget_approved=True)
        jid=job.id;db.commit()
    def fetch(*args,**kwargs):
        assert control_run(engine,jid,"pause")
        return {"comments":[{"id":"one","message":"not committed while paused"}],"next_cursor":"second"}
    monkeypatch.setattr(ingestion_worker,"fetch_comment_batch",fetch)
    assert ingestion_worker.process_one_page(engine,settings,allow_analysis=True)
    with Session(engine) as db:
        job=db.get(CommentIngestionJob,jid)
        assert job.status=="retry" and job.pages_fetched==0 and job.next_cursor is None and job.retry_count==0
        assert db.execute(text("SELECT count(*) FROM analysis_batches WHERE job_id=:j"),{"j":jid}).scalar_one()==0
    assert not ingestion_worker.process_one_page(engine,settings,allow_analysis=True)
    assert control_run(engine,jid,"stop")
    client.close()


def test_post_progress_reports_real_open_stage_and_worker_counts(monkeypatch):
    """Live UI counters describe actual durable tasks, not an animated estimate."""
    from cryptography.fernet import Fernet
    from sqlalchemy import text
    from sqlalchemy.orm import Session
    from app import ingestion, ingestion_worker
    from app.models import CommentIngestionJob, SocialPost
    from app.progress_statistics import post_progress

    settings=get_settings().model_copy(update={
        "comment_ingestion_enabled":True,
        "meta_gateway_enabled":True,
        "ai_real_runs_enabled":True,
        "facebook_token_encryption_key":Fernet.generate_key().decode(),
    })
    monkeypatch.setattr(ingestion,"get_settings",lambda:settings)
    client,workspace=account()
    connection_id,post_id=fixture_page(workspace,settings)
    engine=get_engine()
    with Session(engine) as db:
        job=CommentIngestionJob(workspace_id=workspace,connection_id=connection_id,post_id=post_id,
            execution_kind="analysis",sync_mode="history",status="pending")
        db.add(job)
        db.flush()
        from app.run_state import register_synthetic_run
        register_synthetic_run(db,job,configuration_key="b"*64,budget_approved=True)
        db.execute(text("UPDATE analysis_runs SET profile='real' WHERE job_id=:j"),{"j":job.id})
        db.commit()
        job_id=job.id

    monkeypatch.setattr(ingestion_worker,"fetch_comment_batch",lambda *args,**kwargs:{
        "comments":[
            {"id":"stage-text","message":"A harmless text comment"},
            {"id":"stage-image","attachment":{"media_type":"image","provider_type":"photo"}},
        ],
        "next_cursor":None,
    })
    assert ingestion_worker.process_one_page(engine,settings,allow_analysis=True,real_only=True,
        workspace_id=workspace,job_id=job_id)

    with Session(engine) as db:
        text_task=db.execute(text("""SELECT id FROM processing_tasks
            WHERE batch_id IN (SELECT id FROM analysis_batches WHERE job_id=:j) AND pool='text'"""),
            {"j":job_id}).scalar_one()
        db.execute(text("""UPDATE processing_tasks SET status='running',lease_owner='test-worker',
            lease_until=now()+interval '5 minutes' WHERE id=:id"""),{"id":text_task})
        post=db.get(SocialPost,post_id)
        progress=post_progress(db,workspace,connection_id,[post])[post_id]["analysis"]
        stages={item["stage"]:item for item in progress["stages"]}
        assert stages["text"]["total"]==1
        assert stages["text"]["running"]==1
        assert stages["text"]["processed"]==0
        assert stages["image"]["total"]==1
        assert stages["image"]["queued"]==1
        assert stages["image"]["processed"]==0
        db.rollback()
    client.close()
