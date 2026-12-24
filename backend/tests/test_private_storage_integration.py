"""Real S3 protocol smoke for SS-044/045; only a disposable localhost CI stack."""
import base64
from contextlib import contextmanager
import hashlib
from io import BytesIO
import os
import socket
import threading
import time
from urllib.parse import urlsplit

from cryptography.fernet import Fernet
import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from app import ingestion, ingestion_worker, stored_media
from app.config import get_settings
from app.db import get_engine
from app.media_storage import PrivateStorage, StorageError
from app.media_worker import process_one_media
from app.models import SocialConnection
from test_ingestion_integration import account, fixture_page, ORIGIN

pytestmark = pytest.mark.skipif(
    os.getenv("SAFESPHERE_RUN_S3_TESTS") != "1",
    reason="Requires isolated PostgreSQL and local S3-compatible storage",
)

@contextmanager
def live_test_server():
    # Bind an ephemeral loopback port before starting Uvicorn; no public listener.
    import uvicorn
    from app.main import app
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning", lifespan="off"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        port = listener.getsockname()[1]
        thread.start()
        try:
            deadline = time.monotonic() + 10
            while not server.started and thread.is_alive() and time.monotonic() < deadline:
                time.sleep(0.05)
            assert server.started, "Disposable HTTP server did not start"
            yield f"http://127.0.0.1:{port}"
        finally:
            server.should_exit = True
            thread.join(timeout=10)
            assert not thread.is_alive(), "Disposable HTTP server did not stop"


def browser_playback(client, outsider, rows):
    from playwright.sync_api import sync_playwright
    with live_test_server() as origin, sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            def session(http_client):
                context = browser.new_context()
                context.add_cookies([{"name": cookie.name, "value": cookie.value, "url": origin}
                                     for cookie in http_client.cookies.jar])
                return context
            with session(client) as context:
                page = context.new_page()
                page.goto(origin + "/openapi.json")
                media = {r["media_type"]: f"/media/{r['id']}/content" for r in rows}
                # Real Chromium decoders fetch actual authenticated HTTP/S3 bytes.
                # This is browser transport/decoding smoke, not the Next.js UI.
                page.set_content(f'<img id="image" src="{media["image"]}">'
                                 f'<img id="gif" src="{media["gif"]}">'
                                 f'<video id="video" src="{media["video"]}" muted preload="auto"></video>')
                page.wait_for_function("['image','gif'].every(id => {const el=document.getElementById(id);return el.complete && el.naturalWidth>0})")
                page.wait_for_function("document.getElementById('video').readyState >= 2")
                page.locator("#video").evaluate("(video) => video.play()")
                page.wait_for_function("document.getElementById('video').currentTime > 0.1")
                assert page.locator("#video").evaluate("(video) => video.videoWidth") == 16
            with session(outsider) as context:
                for path in media.values():
                    response = context.request.get(origin + path)
                    assert response.status == 404
        finally:
            browser.close()


def test_capture_and_playback_real_s3_protocol(monkeypatch):
    url = urlsplit(os.environ.get("DATABASE_URL", ""))
    assert (url.hostname, url.username, url.path) == (
        "localhost", "safesphere_media_ci", "/safesphere_media_ci"
    ), "Refusing storage integration on a non-disposable database"
    settings = get_settings().model_copy(update={
        "comment_ingestion_enabled": True,
        "media_storage_enabled": True,
        "media_s3_endpoint": "http://127.0.0.1:9000",
        "media_s3_allow_local_http": True,
        "media_s3_bucket": "safesphere-media-ci",
        "media_s3_access_key": "media-ci-access",
        "media_s3_secret_key": "media-ci-secret-only",
        "facebook_token_encryption_key": Fernet.generate_key().decode(),
    })
    monkeypatch.setattr(ingestion, "get_settings", lambda: settings)
    monkeypatch.setattr(stored_media, "get_settings", lambda: settings)
    engine = get_engine()
    with engine.connect() as db:
        assert db.execute(text("SELECT current_database()")).scalar_one() == "safesphere_media_ci"
        assert db.execute(text("SELECT count(*) FROM media_assets")).scalar_one() == 0

    store = PrivateStorage(settings)
    store.client.create_bucket(Bucket=store.bucket)
    client, workspace = account()
    outsider, _ = account()
    try:
        connection, post = fixture_page(workspace, settings)
        with Session(engine) as db:
            db.get(SocialConnection, connection).retention_days = 7
            db.commit()

        # Locally generated tiny PNG, two-frame GIF and 16x16 VP8 WebM.
        # No personal/provider data, and no third-party media downloads.
        payloads = {
            "image": (base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jS1cAAAAASUVORK5CYII="), "image/png"),
            "gif": (base64.b64decode("R0lGODlhAgACAIEAAP8AAAAAAAAAAAAAACH/C05FVFNDQVBFMi4wAwEAAAAh+QQAFAAAACwAAAAAAgACAAAIBgABCAQQEAAh+QQBFAABACwAAAAAAgACAIEAAP8AAAAAAAAAAAAIBgABCAQQEAA7"), "image/gif"),
            "video": (base64.b64decode("GkXfo59ChoEBQveBAULygQRC84EIQoKEd2VibUKHgQJChYECGFOAZwEAAAAAAAJGEU2bdLpNu4tTq4QVSalmU6yBoU27i1OrhBZUrmtTrIHWTbuMU6uEElTDZ1OsggEjTbuMU6uEHFO7a1OsggIw7AEAAAAAAABZAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAVSalmsCrXsYMPQkBNgIxMYXZmNjEuNy4xMDNXQYxMYXZmNjEuNy4xMDNEiYhAj0AAAAAAABZUrmvIrgEAAAAAAAA/14EBc8WIxFiGaCHVZr6cgQAitZyDdW5kiIEAhoVWX1ZQOIOBASPjg4QO5rKA4JCwgRC6gRCagQJVsIRVuYEBElTDZ/tzc59jwIBnyJlFo4dFTkNPREVSRIeMTGF2ZjYxLjcuMTAzc3PWY8CLY8WIxFiGaCHVZr5nyKFFo4dFTkNPREVSRIeUTGF2YzYxLjE5LjEwMSBsaWJ2cHhnyKFFo4hEVVJBVElPTkSHkzAwOjAwOjAxLjAwMDAwMDAwMAAfQ7Z1QIfngQCjvYEAAIDwAgCdASoQABAAAEcIhYWIhYSIAgICdaoD+AP6Ag1NGAD+/W7z/+OZNzDE/45t//FhPA4oyP/xUQCjlYEA+gCxAQABEBAAGAAYWC/0AAgAAKOVgQH0ALEBAAEQEAAYABhYL/QACAAAo5WBAu4AsQEAARAQABgAGFgv9AAIAAAcU7trkbuPs4EAt4r3gQHxggGj8IED"), "video/webm"),
        }
        # Generate a fully decodable PNG for the model-input fixture.
        from PIL import Image
        png=BytesIO()
        Image.new("RGB",(24,24),"blue").save(png,format="PNG")
        payloads["image"]=(png.getvalue(),"image/png")
        records = [
            {"id": ident, "attachment": {"media_type": kind,
                "source_url": "https://scontent.fbcdn.net/" + ident}}
            for ident, kind in (("image-one", "image"), ("image-two", "image"),
                                ("gif-one", "gif"), ("video-one", "video"))
        ]
        records.append({"id": "text-one", "message": "Synthetic only"})
        monkeypatch.setattr(ingestion_worker, "fetch_comment_batch",
                            lambda *a, **k: {"comments": records, "next_cursor": None})

        @contextmanager
        def download(source, kind):
            payload, mime = payloads[kind]
            with BytesIO(payload) as stream:
                yield stream, hashlib.sha256(payload).hexdigest(), len(payload), mime

        assert client.post("/ingestion/jobs", json={"post_ids": [str(post)]},
                           headers={"Origin": ORIGIN}).status_code == 202
        assert ingestion_worker.process_one_page(engine, settings)
        for _ in range(4):
            assert process_one_media(engine, settings, downloader=download)
        assert not process_one_media(engine, settings, downloader=download)

        with Session(engine) as db:
            rows = db.execute(text("""SELECT m.id,m.media_type,a.storage_key
                FROM comment_media m JOIN media_assets a ON a.id=m.asset_id
                WHERE m.post_id=:p AND m.capture_status='ready' AND a.status='ready'"""),
                {"p": post}).mappings().all()
            assert len(rows) == 4
            assert len({r["storage_key"] for r in rows}) == 3

        keys = store.client.list_objects_v2(Bucket=store.bucket)["Contents"]
        assert len(keys) == 3
        saved = client.get(f"/ingestion/posts/{post}/comments").json()["comments"]
        assert sum(bool(r["attachment"] and r["attachment"].get("stored_media"))
                   for r in saved) == 4

        for row in rows:
            payload, mime = payloads[row["media_type"]]
            path = f"/media/{row['id']}/content"
            full = client.get(path)
            assert full.status_code == 200 and full.content == payload
            assert full.headers["content-type"] == mime
            assert {directive.strip().lower() for directive in full.headers["cache-control"].split(",")} == {"private", "no-store"}
            part = client.get(path, headers={"Range": "bytes=1-3"})
            assert part.status_code == 206 and part.content == payload[1:4]
            assert part.headers["content-range"] == f"bytes 1-3/{len(payload)}"
            assert client.get(path, headers={"Range": "bytes=9999-"}).status_code == 416
            assert outsider.get(path).status_code == 404
            anonymous = httpx.get(f"{settings.media_s3_endpoint}/{store.bucket}/{row['storage_key']}", timeout=5)
            assert anonymous.status_code == 403
            with pytest.raises(StorageError):
                store.open_verified(row["storage_key"], "0" * 64, len(payload), mime)

        if os.getenv("SAFESPHERE_RUN_BROWSER_TESTS") == "1":
            browser_playback(client, outsider, rows)

        # A2 input preparation: explicit internal real-profile fixture, no AI
        # request. It reads only authorized exact-version retained assets.
        from datetime import datetime,timezone
        from app.ai_media_input import prepare_media_source,current_source
        from app.ai_results import digest
        from app.batch_boundary import insert_batch
        from app.models import CommentIngestionJob
        from app.processing_queue import claim_task
        with Session(engine) as db:
            members=db.execute(text("""SELECT v.comment_id,v.version,v.snapshot
                FROM comment_versions v JOIN comment_media m ON m.comment_id=v.comment_id
                AND m.content_version=v.version WHERE m.post_id=:p AND m.capture_status='ready'
                ORDER BY v.comment_id"""),{"p":post}).all()
            job=CommentIngestionJob(workspace_id=workspace,connection_id=connection,post_id=post,
                execution_kind="analysis",sync_mode="history",status="awaiting_analysis",pages_fetched=1)
            db.add(job);db.flush()
            db.execute(text("""INSERT INTO analysis_runs(job_id,workspace_id,connection_id,post_id,profile,
                configuration_key,status,budget_approved) VALUES(:j,:w,:c,:p,'real',:key,'active',true)"""),
                {"j":job.id,"w":workspace,"c":connection,"p":post,"key":digest("offline-a2-fixture")})
            insert_batch(db,job,[tuple(m) for m in members],datetime.now(timezone.utc),lane="history",page_number=1)
            db.commit()
        tasks=[]
        for kind in ("image","gif","video"):
            task=claim_task(engine,kind,workspace_id=workspace,real_only=True)
            assert task is not None
            tasks.append(task)
            assert current_source(engine,task["id"],"wrong-owner") is None
            with prepare_media_source(engine,settings,task["id"],task["lease_owner"]) as (source,stream):
                assert source.kind==kind and stream.read()==payloads[kind][0]
        # Mock Responses inference over the real retained PNG and actual
        # decoder. No paid request, live model, real approval or user data.
        import json
        from uuid import uuid4
        from decimal import Decimal
        from app import a2_provider as a2
        from app.ai_results import current_results
        image_task=tasks[0]
        a2settings=settings.model_copy(update={"ai_a2_enabled":True,"ai_a2_data_transfer_approved":True,
            "ai_a2_decoder_isolation_approved":True,"ai_openai_api_key":"synthetic-media-key"})
        calls=[]
        def mock_provider(request):
            assert str(request.url)=="https://api.openai.com/v1/responses"
            body=json.loads(request.content)
            content=body["input"][1]["content"]
            data=json.loads(content[0]["text"])
            assert content[-1]["image_url"].startswith("data:image/jpeg;base64,")
            assert "storage_key" not in str(data) and body["store"] is False
            calls.append(data)
            output={"comment_id":data["comment_id"],"content_version":data["content_version"],"stage":"image",
                "language":"unknown","primary_label":"safe","labels":["safe"],"severity":"none",
                "explanation":"Mock visual fixture","coverage":"complete","requires_review":False,
                "uncertainty":"low","observations":[{"frame_index":0,"observation":"Blue square","visible_text":""}]}
            return httpx.Response(200,json={"id":"resp_"+uuid4().hex,"model":"fixture-visual","service_tier":"default",
                "status":"completed","usage":{"input_tokens":100,"input_tokens_details":{"cached_tokens":20},
                "output_tokens":40,"output_tokens_details":{"reasoning_tokens":0},"total_tokens":140},
                "output":[{"type":"message","role":"assistant","status":"completed",
                    "content":[{"type":"output_text","text":json.dumps(output)}]}]})
        factory=lambda:httpx.Client(transport=httpx.MockTransport(mock_provider))
        assert a2.execute_claimed_media(engine,a2settings,image_task["id"],image_task["lease_owner"],client_factory=factory)=="blocked"
        assert not calls
        with Session(engine) as db:
            j=db.execute(text("SELECT job_id FROM analysis_batches WHERE id=:b"),{"b":image_task["batch_id"]}).scalar_one()
            model=db.execute(text("""INSERT INTO model_registry(provider,model_id,revision,stage,capability_key,
                verification_source,verified_at,enabled) VALUES('openai','fixture-visual','fixture','image',:key,
                'synthetic CI only',now(),true) RETURNING id"""),{"key":digest("vision-fixture")}).scalar_one()
            price=db.execute(text("""INSERT INTO ai_price_catalog(model_revision_id,mode,currency,rates,markup_eligible,
                source,effective_at,verified_at) VALUES(:m,'online','USD',
                '{"input_tokens":"0.00001","cached_input_tokens":"0.000001","output_tokens":"0.00002"}',
                true,'synthetic fixture only',now(),now()) RETURNING id"""),{"m":model}).scalar_one()
            keys={"j":j,"w":workspace,"c":connection,"p":post,"m":model,"price":price,
                "prompt":a2.PROMPT_KEY,"policy":a2.POLICY_KEY,"extractor":a2.EXTRACTOR_KEY}
            db.execute(text("""INSERT INTO analysis_run_models(job_id,stage,model_revision_id,prompt_key,policy_key,extractor_key)
                VALUES(:j,'image',:m,:prompt,:policy,:extractor)"""),keys)
            db.execute(text("INSERT INTO ai_workspace_budgets(workspace_id,cap_usd,approved_at) VALUES(:w,10,now())"),keys)
            db.execute(text("""INSERT INTO ai_run_budgets(job_id,workspace_id,connection_id,post_id,cap_usd,approved_at)
                VALUES(:j,:w,:c,:p,10,now())"""),keys)
            db.execute(text("""INSERT INTO ai_a2_model_approvals(model_revision_id,price_id,prompt_key,policy_key,extractor_key,
                evaluation_artifact_hash,max_input_tokens,max_output_tokens,max_image_tokens_per_frame,approved_at,expires_at)
                VALUES(:m,:price,:prompt,:policy,:extractor,:artifact,32768,1024,2048,now(),now()+interval '1 hour')"""),
                {**keys,"artifact":digest("synthetic evaluation fixture")})
            db.commit()
        assert a2.execute_claimed_media(engine,a2settings,image_task["id"],image_task["lease_owner"],client_factory=factory)=="blocked"
        assert not calls
        with Session(engine) as db:
            owner=db.execute(text("SELECT user_id FROM workspace_memberships WHERE workspace_id=:w AND role='owner'"),keys).scalar_one()
            db.execute(text("""INSERT INTO ai_media_transfer_approvals(workspace_id,connection_id,provider,policy_key,
                approved_by,approved_at,expires_at) VALUES(:w,:c,'openai',:policy,:owner,now(),now()+interval '1 hour')"""),
                {**keys,"owner":owner})
            db.commit()
        assert a2.execute_claimed_media(engine,a2settings,image_task["id"],image_task["lease_owner"],client_factory=factory)=="completed"
        assert len(calls)==1
        with Session(engine) as db:
            result=current_results(db,workspace,connection,post,j,image_task["comment_id"])[0]
            assert result["payload"]["media_manifest"]["ocr_method"]=="model_visual_reading_unverified"
            assert result["payload"]["primary_label"]=="safe"
            cost=db.execute(text("SELECT total_usd FROM ai_cost_events WHERE task_id=:id"),{"id":image_task["id"]}).scalar_one()
            assert cost==Decimal("0.002106")
        # Scoped worker must wait for pending capture, not spend an attempt.
        from app.a2_worker import readiness,process_one_media_stage
        assert readiness(engine,a2settings)["a2_configured"]
        with Session(engine) as db:
            other_image=db.execute(text("""SELECT id,comment_id FROM processing_tasks WHERE batch_id=:b
                AND pool='image' AND id<>:first"""),{"b":image_task["batch_id"],"first":image_task["id"]}).mappings().one()
            db.execute(text("UPDATE comment_media SET capture_status='pending' WHERE comment_id=:id"),
                {"id":other_image["comment_id"]})
            db.commit()
        assert process_one_media_stage(engine,a2settings,workspace,j,"image",client_factory=factory)=="idle"
        with Session(engine) as db:
            assert db.execute(text("SELECT attempts FROM processing_tasks WHERE id=:id"),{"id":other_image["id"]}).scalar_one()==0
            db.execute(text("UPDATE comment_media SET capture_status='ready' WHERE comment_id=:id"),
                {"id":other_image["comment_id"]})
            db.commit()
        assert process_one_media_stage(engine,a2settings,workspace,j,"image",client_factory=factory)=="completed"
        assert len(calls)==2
        assert process_one_media_stage(engine,a2settings,workspace,j,"image",client_factory=factory)=="idle"
        # A retained object is inaccessible once the DB retention deadline passes.
        with Session(engine) as db:
            db.execute(text("UPDATE comment_media SET retention_until=now()-interval '1 day' WHERE post_id=:p"), {"p": post})
            db.commit()
        with Session(engine) as db:
            assert current_results(db,workspace,connection,post,j,image_task["comment_id"])==[]
        for task in tasks:
            with pytest.raises(StorageError):
                with prepare_media_source(engine,settings,task["id"],task["lease_owner"]):
                    pytest.fail("Expired media input")
        for row in rows:
            assert client.get(f"/media/{row['id']}/content").status_code == 404
        saved = client.get(f"/ingestion/posts/{post}/comments").json()["comments"]
        assert all(r["attachment"]["source_url"] is None
                   for r in saved if r["attachment"])
        assert client.delete("/facebook/connection", params={"connection_id": str(connection)},
                             headers={"Origin": ORIGIN}).status_code == 200
        for row in rows:
            assert client.get(f"/media/{row['id']}/content").status_code == 404
    finally:
        client.close()
        outsider.close()


def test_retirement_erases_only_verified_generation_on_real_s3(monkeypatch):
    from botocore.exceptions import ClientError
    from app.media_cleanup import process_asset
    url = urlsplit(os.environ.get("DATABASE_URL", ""))
    assert (url.hostname, url.username, url.path) == (
        "localhost", "safesphere_media_ci", "/safesphere_media_ci"
    ), "Refusing storage integration on a non-disposable database"
    settings=get_settings().model_copy(update={
        "comment_ingestion_enabled":True,
        "media_storage_enabled":True,"media_cleanup_enabled":True,
        "media_s3_endpoint":"http://127.0.0.1:9000","media_s3_allow_local_http":True,
        "media_s3_bucket":"safesphere-retirement-ci","media_s3_access_key":"media-ci-access",
        "media_s3_secret_key":"media-ci-secret-only","facebook_token_encryption_key":Fernet.generate_key().decode(),
    })
    monkeypatch.setattr(ingestion,"get_settings",lambda:settings)
    monkeypatch.setattr(stored_media,"get_settings",lambda:settings)
    engine=get_engine()
    store=PrivateStorage(settings)
    store.client.create_bucket(Bucket=store.bucket)
    client,workspace=account()
    try:
        connection,post=fixture_page(workspace,settings)
        with Session(engine) as db:
            db.get(SocialConnection,connection).retention_days=1
            db.commit()
        payload=base64.b64decode("R0lGODlhAgACAIEAAP8AAAAAAAAAAAAAACH/C05FVFNDQVBFMi4wAwEAAAAh+QQAFAAAACwAAAAAAgACAAAIBgABCAQQEAAh+QQBFAABACwAAAAAAgACAIEAAP8AAAAAAAAAAAAIBgABCAQQEAA7")
        sha=hashlib.sha256(payload).hexdigest()
        records=[{"id":"retirement-one","attachment":{"media_type":"gif","source_url":"https://scontent.fbcdn.net/synthetic"}}]
        monkeypatch.setattr(ingestion_worker,"fetch_comment_batch",lambda *a,**k:{"comments":records,"next_cursor":None})
        @contextmanager
        def download(source,kind):
            with BytesIO(payload) as stream:
                yield stream,sha,len(payload),"image/gif"
        assert client.post("/ingestion/jobs",json={"post_ids":[str(post)]},headers={"Origin":ORIGIN}).status_code==202
        assert ingestion_worker.process_one_page(engine,settings)
        assert process_one_media(engine,settings,downloader=download)
        with Session(engine) as db:
            row=db.execute(text("""SELECT a.id,a.storage_key,m.id AS media_id FROM media_assets a JOIN comment_media m ON m.asset_id=a.id
                WHERE a.workspace_id=:w AND a.connection_id=:c"""),{"w":workspace,"c":connection}).mappings().one()
            old=dict(row)
        # Provider must actually enforce the conditional deletion contract.
        with pytest.raises(ClientError) as wrong:
            store.client.delete_object(Bucket=store.bucket,Key=old["storage_key"],IfMatch='"00000000000000000000000000000000"')
        assert wrong.value.response["ResponseMetadata"]["HTTPStatusCode"]==412
        assert store._head(old["storage_key"]) is not None
        assert process_asset(engine,settings,workspace,connection,old["id"])=="blocked"
        with Session(engine) as db:
            db.execute(text("UPDATE media_assets SET created_at=now()-interval '2 days' WHERE id=:a"),{"a":old["id"]})
            db.execute(text("UPDATE comment_media SET retention_until=now()-interval '1 day' WHERE asset_id=:a"),{"a":old["id"]})
            db.commit()
        assert process_asset(engine,settings,workspace,connection,old["id"])=="retired"
        assert store._head(old["storage_key"]) is None
        assert client.get(f"/media/{old['media_id']}/content").status_code==404
        saved=client.get(f"/ingestion/posts/{post}/comments").json()["comments"]
        assert saved[0]["attachment"]["source_url"] is None
        # New occurrence of identical permitted bytes uses a fresh key, not a retired one.
        records.append({"id":"retirement-two","attachment":{"media_type":"gif","source_url":"https://scontent.fbcdn.net/synthetic2"}})
        assert client.post("/ingestion/jobs",json={"post_ids":[str(post)]},headers={"Origin":ORIGIN}).status_code==202
        assert ingestion_worker.process_one_page(engine,settings)
        assert process_one_media(engine,settings,downloader=download)
        with Session(engine) as db:
            fresh=db.execute(text("""SELECT storage_key FROM media_assets
                WHERE workspace_id=:w AND connection_id=:c AND status='ready'"""),
                {"w":workspace,"c":connection}).scalar_one()
        assert fresh!=old["storage_key"] and store._head(fresh) is not None
    finally:
        client.close()


def test_ss049_integrated_mixed_ai_two_page_benchmark(monkeypatch):
    """Actual persisted worker and S3/decoder path; only synthetic HTTP usage."""
    from concurrent.futures import ThreadPoolExecutor
    from datetime import datetime,timezone,timedelta
    from decimal import Decimal
    from types import SimpleNamespace
    from uuid import uuid4
    import json
    from app import real_run,a1_provider,a2_provider
    from app.ai_results import digest
    from app.ai_costs import calculate
    from app.comment_versions import persist_page
    from app.models import CommentIngestionJob
    from benchmarks.ai_throughput import p95
    from benchmarks.a2_live_eval import generated
    from test_a1_provider import response
    url=urlsplit(os.environ["DATABASE_URL"])
    assert (url.hostname,url.username,url.path)==("localhost","safesphere_media_ci","/safesphere_media_ci")
    settings=get_settings().model_copy(update={"ai_real_runs_enabled":True,"comment_ingestion_enabled":True,
        "meta_gateway_enabled":True,"outbox_dispatch_enabled":True,"meta_webhook_enabled":True,
        "ai_a1_enabled":True,"ai_a1_data_transfer_approved":True,"ai_a2_enabled":True,
        "ai_a2_data_transfer_approved":True,"ai_a2_decoder_isolation_approved":True,
        "ai_openai_api_key":"synthetic-benchmark-key","media_storage_enabled":True,
        "media_s3_endpoint":"http://127.0.0.1:9000","media_s3_allow_local_http":True,
        "media_s3_bucket":"safesphere-benchmark-ci","media_s3_access_key":"media-ci-access",
        "media_s3_secret_key":"media-ci-secret-only","facebook_token_encryption_key":Fernet.generate_key().decode()})
    engine=get_engine()
    store=PrivateStorage(settings);store.client.create_bucket(Bucket=store.bucket)
    client,w=account();c,p=fixture_page(w,settings)
    try:
        with Session(engine) as db:
            owner=db.execute(text("SELECT user_id FROM workspace_memberships WHERE workspace_id=:w AND role='owner'"),{"w":w}).scalar_one()
            db.get(SocialConnection,c).retention_days=7
            db.execute(text("INSERT INTO ai_workspace_budgets(workspace_id,cap_usd,approved_at) VALUES(:w,100,now())"),{"w":w})
            models={};names={}
            for stage in real_run.STAGES:
                adapter=a1_provider if stage=="text" else a2_provider
                names[stage]="fixture-"+stage+"-"+uuid4().hex
                m=db.execute(text("""INSERT INTO model_registry(provider,model_id,revision,stage,capability_key,
                    verification_source,verified_at,enabled) VALUES('openai',:name,'fixture',:stage,:key,'CI fixture only',now(),true)
                    RETURNING id"""),{"name":names[stage],"stage":stage,"key":digest("fixture-"+stage)}).scalar_one()
                models[stage]=m
                price=db.execute(text("""INSERT INTO ai_price_catalog(model_revision_id,mode,currency,rates,markup_eligible,
                    source,effective_at,verified_at) VALUES(:m,'online','USD',
                    '{"input_tokens":"0.00001","cached_input_tokens":"0.000001","output_tokens":"0.00002"}',true,
                    'CI fixture only',now(),now()) RETURNING id"""),{"m":m}).scalar_one()
                values={"m":m,"price":price,"prompt":adapter.PROMPT_KEY,"policy":adapter.POLICY_KEY,
                    "extractor":adapter.EXTRACTOR_KEY,"artifact":digest("fixture")}
                if stage=="text":
                    db.execute(text("""INSERT INTO ai_a1_model_approvals(model_revision_id,price_id,prompt_key,policy_key,extractor_key,
                        evaluation_artifact_hash,max_input_tokens,max_output_tokens,approved_at,expires_at)
                        VALUES(:m,:price,:prompt,:policy,:extractor,:artifact,32768,1024,now(),now()+interval '1 hour')"""),values)
                else:
                    db.execute(text("""INSERT INTO ai_a2_model_approvals(model_revision_id,price_id,prompt_key,policy_key,extractor_key,
                        evaluation_artifact_hash,max_input_tokens,max_output_tokens,max_image_tokens_per_frame,approved_at,expires_at)
                        VALUES(:m,:price,:prompt,:policy,:extractor,:artifact,65536,1024,2048,now(),now()+interval '1 hour')"""),values)
            db.commit()
        with Session(engine) as db:
            params={"w":w,"c":c,"p":p,"owner":owner,"policy":a1_provider.POLICY_KEY}
            db.execute(text("""INSERT INTO ai_text_transfer_approvals(workspace_id,connection_id,provider,policy_key,
                approved_by,approved_at,expires_at) VALUES(:w,:c,'openai',:policy,:owner,now(),now()+interval '1 hour')"""),params)
            db.execute(text("""INSERT INTO ai_media_transfer_approvals(workspace_id,connection_id,provider,policy_key,
                approved_by,approved_at,expires_at) VALUES(:w,:c,'openai',:policy,:owner,now(),now()+interval '1 hour')"""),
                {**params,"policy":a2_provider.POLICY_KEY})
            db.execute(text("""INSERT INTO post_webhook_subscriptions(post_id,workspace_id,connection_id,enabled)
                VALUES(:p,:w,:c,true)"""),params)
            db.commit()

        j=real_run.start_run(engine,settings,w,p,owner,models=models,cap_usd="50",monitor=True)
        payloads={kind:generated(kind,"Synthetic benchmark") for kind in ("image","gif","video")}
        @contextmanager
        def download(source,kind):
            data,mime=payloads[kind]
            with BytesIO(data) as stream:
                yield stream,hashlib.sha256(data).hexdigest(),len(data),mime
        records=[]
        for page in range(2):
            batch=[]
            for i in range(100):
                record={"id":f"bench-{page}-{i}","message":"Synthetic test comment"}
                if i>=88:
                    kind="image" if i<96 else "gif" if i<99 else "video"
                    record["attachment"]={"media_type":kind,"source_url":f"https://scontent.fbcdn.net/bench-{page}-{i}"}
                batch.append(record)
            records.append(batch)
        fetched=[]
        def fetch(*args,**kwargs):
            cursor=args[4];fetched.append(cursor)
            index=0 if cursor is None else 1
            assert cursor in (None,"next")
            return {"comments":records[index],"next_cursor":"next" if index==0 else None}
        monkeypatch.setattr(ingestion_worker,"fetch_comment_batch",fetch)
        calls=[];lock=threading.Lock()
        def handler(request):
            assert str(request.url)==a1_provider.ENDPOINT
            body=json.loads(request.content)
            stage=next(s for s,n in names.items() if n==body["model"])
            content=body["input"][1]["content"]
            data=json.loads(content if stage=="text" else content[0]["text"])
            time.sleep(0.005)
            with lock: calls.append(stage)
            ident=SimpleNamespace(comment_id=data["comment_id"],content_version=data["content_version"])
            if stage=="text":
                return httpx.Response(200,json=response(ident,names[stage]))
            partial=data["partial_input"]
            out={"comment_id":data["comment_id"],"content_version":data["content_version"],"stage":stage,"language":"unknown",
                "primary_label":"uncertain" if partial else "safe","labels":["uncertain" if partial else "safe"],
                "severity":"low" if partial else "none","explanation":"Synthetic benchmark only",
                "coverage":"partial" if partial else "complete","requires_review":partial,"uncertainty":"high" if partial else "low",
                "observations":[{"frame_index":data["manifest"]["frames"][0]["index"],"observation":"Generated frame","visible_text":""}]}
            return httpx.Response(200,json={"id":"resp_"+uuid4().hex,"model":names[stage],"service_tier":"default",
                "status":"completed","usage":{"input_tokens":100,"input_tokens_details":{"cached_tokens":20},
                "output_tokens":40,"output_tokens_details":{"reasoning_tokens":0},"total_tokens":140},
                "output":[{"type":"message","role":"assistant","status":"completed","content":[{"type":"output_text","text":json.dumps(out)}]}]})
        factory=lambda:httpx.Client(transport=httpx.MockTransport(handler))
        reports=[]
        for page in range(2):
            began=time.perf_counter()
            assert real_run.process_one(engine,settings,w,j,"history")=="fetched"
            assert len(fetched)==page+1
            assert real_run.process_one(engine,settings,w,j,"history")=="idle"
            for _ in range(12):
                assert process_one_media(engine,settings,downloader=download)
            if page==0:
                with Session(engine) as db:
                    persist_page(db,SimpleNamespace(workspace_id=w,connection_id=c,post_id=p),
                        [{"id":"bench-fresh","message":"Fresh synthetic comment"}],datetime.now(timezone.utc))
                    db.commit()
                # A full historical page can fill the 100-event dispatcher limit.
                # The following bounded scheduler round must route the fresh item.
                outcomes=[real_run.process_one(engine,settings,w,j,"fresh") for _ in range(2)]
                assert outcomes.count("routed")==1 and set(outcomes)<={"idle","routed"}
                assert real_run.process_one(engine,settings,w,j,"history")=="idle"
            def pool(stage,count):
                started=time.perf_counter();times=[]
                for _ in range(count):
                    start=time.perf_counter()
                    outcome=real_run.process_one(engine,settings,w,j,stage,client_factory=factory)
                    assert outcome=="completed",(stage,outcome)
                    times.append((time.perf_counter()-start)*1000)
                return stage,{"count":count,"wall_ms":round((time.perf_counter()-started)*1000,3),"p95_ms":p95(times)}
            # Independent modality pools with actual DB locks and provider adapters.
            with ThreadPoolExecutor(max_workers=4) as threads:
                tasks=[threads.submit(pool,s,n) for s,n in (("text",101 if page==0 else 100),("image",8),("gif",3),("video",1))]
                stats=dict(t.result(timeout=180) for t in tasks)
            # Mixed members cannot release the next fetch without fusion.
            assert real_run.process_one(engine,settings,w,j,"history")=="idle"
            name,stat=pool("fusion",12);stats[name]=stat
            elapsed=(time.perf_counter()-began)*1000
            with Session(engine) as db:
                job=db.get(CommentIngestionJob,j)
                assert job.pages_fetched==page+1
                assert job.status==("pending" if page==0 else "failed") # sampled video is explicitly partial
                assert db.execute(text("SELECT count(*) FROM analysis_batches WHERE job_id=:j AND lane='history' AND status='closed'"),{"j":j}).scalar_one()==page+1
                assert db.execute(text("SELECT count(*) FROM analysis_run_current WHERE job_id=:j AND outcome='partial'"),{"j":j}).scalar_one()==page+1
                if page==0:
                    job.available_at=datetime.now(timezone.utc)-timedelta(seconds=1);db.commit()
            reports.append({"page":page+1,"wall_ms":round(elapsed,3),"pools":stats})
        with Session(engine) as db:
            assert db.execute(text("SELECT count(*) FROM analysis_run_current WHERE job_id=:j"),{"j":j}).scalar_one()==201
            assert db.execute(text("SELECT count(*) FROM analysis_run_current WHERE job_id=:j AND outcome='analyzed'"),{"j":j}).scalar_one()==199
            actual=db.execute(text("""SELECT count(*),sum(e.total_usd) FROM ai_cost_events e
                JOIN ai_cost_reservations r ON r.id=e.reservation_id WHERE r.job_id=:j"""),{"j":j}).one()
            assert actual[0]==225==len(calls)
            rates={"input_tokens":"0.00001","cached_input_tokens":"0.000001","output_tokens":"0.00002"}
            _,_,expected=calculate(rates,{"input_tokens":80,"cached_input_tokens":20,"output_tokens":40},True)
            assert actual[1]==expected*225
        wall=sum(x["wall_ms"] for x in reports)
        print("SS049_INTEGRATED "+json.dumps({"kind":"disposable_db_s3_mock_provider","pages":reports,
            "historical_members":200,"fresh_members":1,"provider_requests":225,"fusion_results":24,
            "synthetic_billed_usd":str(actual[1]),"historical_members_per_second":round(200000/wall,3),
            "million_projection_hours_at_fixture_mean":round(wall/2*10000/3600000,4),
            "limitations":"Mock provider usage/latency; not real price, accuracy or production SLA."},allow_nan=False))
    finally:
        client.close()


def test_real_private_a4_bengali_report(monkeypatch,tmp_path):
    from test_ai_incidents import exercise_cases_and_reports
    exercise_cases_and_reports(monkeypatch,tmp_path,real_storage=True)

def test_disposable_private_object_restore():
    from uuid import uuid4
    from app.media_storage import object_key
    url=urlsplit(os.environ["DATABASE_URL"])
    assert (url.hostname,url.username,url.path)==("localhost","safesphere_media_ci","/safesphere_media_ci")
    settings=get_settings().model_copy(update={"media_storage_enabled":True,"media_s3_endpoint":"http://127.0.0.1:9000",
        "media_s3_allow_local_http":True,"media_s3_access_key":"media-ci-access","media_s3_secret_key":"media-ci-secret-only"})
    source=PrivateStorage(settings.model_copy(update={"media_s3_bucket":"safesphere-restore-source-ci"}))
    target=PrivateStorage(settings.model_copy(update={"media_s3_bucket":"safesphere-restore-target-ci"}))
    source.client.create_bucket(Bucket=source.bucket);target.client.create_bucket(Bucket=target.bucket)
    data=base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jS1cAAAAASUVORK5CYII=")
    sha=hashlib.sha256(data).hexdigest();key=object_key(uuid4(),uuid4(),sha,uuid4());mime="image/png"
    try:
        source.put_verified(key,BytesIO(data),sha,len(data),mime)
        body=source.open_verified(key,sha,len(data),mime)
        try:raw=body.read(len(data)+1)
        finally:body.close()
        assert hashlib.sha256(raw).hexdigest()==sha
        target.put_verified(key,BytesIO(raw),sha,len(data),mime)
        restored=target.open_verified(key,sha,len(data),mime)
        try:assert restored.read()==data
        finally:restored.close()
    finally:
        for obj in (source,target):
            obj.client.delete_object(Bucket=obj.bucket,Key=key)
            obj.client.delete_bucket(Bucket=obj.bucket)
