"""SS-044 capture worker: exact comment-version occurrence, scoped asset reserve,
network outside SQL locks, fenced completion and tracked orphan reservations."""
from datetime import datetime,timedelta,timezone
from uuid import uuid4

from sqlalchemy import select,text
from sqlalchemy.orm import Session

from .media_download import download_media,MediaUnavailable,MediaRetry
from .media_storage import PrivateStorage,StorageError,storage_configured,object_key,valid_object_key,storage_key,key_matches_provider
from .models import SocialConnection,SocialComment,Workspace

MAX_ATTEMPTS=5

def _claim(engine):
    with Session(engine) as db:
        row=db.execute(text("""SELECT m.id FROM comment_media m
            JOIN social_connections c ON c.id=m.connection_id AND c.workspace_id=m.workspace_id
            WHERE ((m.capture_status IN ('pending','retry') AND m.capture_due_at<=now())
                OR (m.capture_status='running' AND m.capture_lease_until<now()))
              AND NOT m.is_demo AND NOT c.is_demo AND c.status='connected' AND c.encrypted_token IS NOT NULL
              AND c.retention_days IS NOT NULL AND c.capabilities->>'selected'='true'
            ORDER BY m.capture_due_at,m.id LIMIT 1 FOR UPDATE OF m SKIP LOCKED""")).scalar_one_or_none()
        if row is None:
            return None
        result=db.execute(text("""UPDATE comment_media SET capture_status='running',capture_lease_owner=:owner,
            capture_lease_until=now()+interval '300 seconds',capture_attempts=capture_attempts+1
            WHERE id=:id RETURNING *"""),{"id":row,"owner":uuid4().hex}).mappings().one()
        db.commit()
        return dict(result)

def _scope(db,e,*,lock=False):
    workspace=db.scalar(select(Workspace).where(Workspace.id==e["workspace_id"]).with_for_update()) if lock else db.get(Workspace,e["workspace_id"])
    conn_stmt=select(SocialConnection).where(SocialConnection.id==e["connection_id"])
    row_stmt=select(SocialComment).where(SocialComment.id==e["comment_id"])
    conn=db.scalar(conn_stmt.with_for_update() if lock else conn_stmt)
    row=db.scalar(row_stmt.with_for_update() if lock else row_stmt)
    if (workspace is None or workspace.status!="active" or conn is None or conn.workspace_id!=e["workspace_id"]
        or conn.is_demo or conn.provider!="facebook" or conn.status!="connected" or not conn.encrypted_token
        or not (conn.capabilities or {}).get("selected") or "pages_read_user_content" not in (conn.granted_scopes or [])
        or not conn.retention_days or row is None or row.is_demo or row.workspace_id!=e["workspace_id"]
        or row.connection_id!=conn.id or row.post_id!=e["post_id"] or row.current_version!=e["content_version"]
        or row.source_status!="available"):
        return None
    metadata=row.attachment_metadata
    if not isinstance(metadata,dict) or metadata.get("media_type")!=e["media_type"]:
        return None
    return conn,metadata

def _leased(db,e):
    row=db.execute(text("SELECT capture_status,capture_lease_owner,capture_lease_until FROM comment_media WHERE id=:id FOR UPDATE"),{"id":e["id"]}).mappings().one_or_none()
    return bool(row and row["capture_status"]=="running" and row["capture_lease_owner"]==e["capture_lease_owner"]
                and row["capture_lease_until"]>datetime.now(timezone.utc))

def _finish(db,e,status,error=None,delay=0):
    db.execute(text("""UPDATE comment_media SET capture_status=:status,capture_error=:error,capture_lease_owner=NULL,
        capture_lease_until=NULL,capture_due_at=now()+make_interval(secs=>:delay) WHERE id=:id AND capture_lease_owner=:owner"""),
        {"id":e["id"],"owner":e["capture_lease_owner"],"status":status,"error":error,"delay":float(delay)})

def _fail(engine,e,status,error):
    with Session(engine) as db:
        scope=_scope(db,e,lock=True)
        if _leased(db,e):
            if scope is None:
                status,error="cancelled","Comment version or authorization changed"
            if status=="retry" and e["capture_attempts"]>=MAX_ATTEMPTS:
                status="failed"
            _finish(db,e,status,error,min(300,2**min(e["capture_attempts"],8)))
            db.commit()

def _reserve(engine,e,credential,sha,size,mime,settings=None):
    new_id=uuid4()
    key=object_key(e["workspace_id"],e["connection_id"],sha,new_id)
    if settings is not None:key=storage_key(settings,key)
    with Session(engine) as db:
        scope=_scope(db,e,lock=True)
        if not _leased(db,e):
            return None
        if scope is None or scope[0].encrypted_token!=credential:
            _finish(db,e,"cancelled","Comment version or authorization changed")
            db.commit()
            return None
        asset=db.execute(text("""INSERT INTO media_assets(id,workspace_id,connection_id,sha256_hex,storage_key,mime_type,file_size_bytes)
            VALUES (:id,:w,:c,:sha,:key,:mime,:size)
            ON CONFLICT(workspace_id,connection_id,sha256_hex) WHERE status IN ('reserved','ready')
            DO UPDATE SET sha256_hex=excluded.sha256_hex
            RETURNING id,storage_key,mime_type,file_size_bytes"""),
            {"id":new_id,"w":e["workspace_id"],"c":e["connection_id"],"sha":sha,"key":key,"mime":mime,"size":size}).mappings().one()
        if ((asset["mime_type"],asset["file_size_bytes"])!=(mime,size)
                or not valid_object_key(asset["storage_key"],e["workspace_id"],e["connection_id"],sha,asset["id"])
                or (settings is not None and not key_matches_provider(settings,asset["storage_key"]))):
            raise StorageError("Asset metadata conflict")
        key=asset["storage_key"]
        # Persist the reference before external upload. Crash/revocation leaves a
        # tracked reservation, never an untraceable object.
        db.execute(text("UPDATE comment_media SET asset_id=:asset WHERE id=:id"),{"asset":asset["id"],"id":e["id"]})
        db.commit()
        return asset["id"],key

def _complete(engine,e,credential,asset,key,sha,size,mime):
    with Session(engine) as db:
        scope=_scope(db,e,lock=True)
        if not _leased(db,e):
            return False
        if scope is None or scope[0].encrypted_token!=credential:
            _finish(db,e,"cancelled","Comment version or authorization changed")
            db.commit()
            return False
        now=datetime.now(timezone.utc)
        updated=db.execute(text("""UPDATE media_assets SET status='ready',ready_at=coalesce(ready_at,:now)
            WHERE id=:asset AND workspace_id=:w AND connection_id=:c AND storage_key=:key
              AND status IN ('reserved','ready')"""),{"now":now,"asset":asset,"w":e["workspace_id"],"c":e["connection_id"],"key":key})
        if updated.rowcount!=1:
            _finish(db,e,"cancelled","Asset generation retired")
            db.commit()
            return False
        db.execute(text("""UPDATE comment_media SET storage_key=:key,sha256_hex=:sha,mime_type=:mime,file_size_bytes=:size,
            captured_at=:now,retention_until=:expiry,source_url=NULL WHERE id=:id AND asset_id=:asset"""),
            {"key":key,"sha":sha,"mime":mime,"size":size,"now":now,"expiry":now+timedelta(days=scope[0].retention_days),"id":e["id"],"asset":asset})
        _finish(db,e,"ready")
        db.commit()
        return True

def process_one_media(engine,settings,*,storage_factory=PrivateStorage,downloader=download_media):
    if not settings.comment_ingestion_enabled or not storage_configured(settings):
        return False
    e=_claim(engine)
    if e is None:
        return False
    with Session(engine) as db:
        scope=_scope(db,e)
        credential=scope[0].encrypted_token if scope else None
        url=scope[1].get("source_url") if scope else None
    if scope is None:
        _fail(engine,e,"cancelled","Comment version or authorization changed")
        return True
    if e["capture_attempts"]>MAX_ATTEMPTS:
        _fail(engine,e,"failed","Capture retry limit reached")
        return True
    try:
        with downloader(url,e["media_type"]) as (source,sha,size,mime):
            reserved=_reserve(engine,e,credential,sha,size,mime,settings)
            if reserved is None:
                return True
            asset,key=reserved
            storage_factory(settings).put_verified(key,source,sha,size,mime)
            _complete(engine,e,credential,asset,key,sha,size,mime)
    except MediaUnavailable:
        _fail(engine,e,"unavailable","Permitted media source unavailable or unsupported")
    except (MediaRetry,StorageError):
        _fail(engine,e,"retry","Temporary media capture or storage failure")
    return True


def run_worker(*,check_only=False):
    import logging
    import time
    import signal
    from .config import get_settings
    from .db import get_engine
    from .ingestion_worker import check_worker_ready
    logging.basicConfig(level=logging.INFO)
    log=logging.getLogger("safesphere.media")
    settings=get_settings()
    if not storage_configured(settings) or not settings.comment_ingestion_enabled:
        raise SystemExit("Media capture requires explicit storage configuration and ingestion enablement")
    engine=get_engine()
    try:
        check_worker_ready(engine,settings)
        with engine.connect() as db:
            db.execute(text("SELECT cleanup_due_at FROM media_assets LIMIT 0"))
    except Exception:
        raise SystemExit("Media worker schema/configuration preflight failed") from None
    if check_only:
        return
    stopped=False
    def stop(*args):
        nonlocal stopped
        stopped=True
    signal.signal(signal.SIGINT,stop)
    signal.signal(signal.SIGTERM,stop)
    from .ops import heartbeat
    while not stopped:
        try:
            worked=process_one_media(engine,settings)
            heartbeat(engine,settings,'media')
        except Exception:
            log.error("Media capture iteration failed; retrying")
            heartbeat(engine,settings,"media",error=True)
            worked=False
        if not worked:
            time.sleep(1)


if __name__=="__main__":
    import argparse
    parser=argparse.ArgumentParser(description="SafeSphere private media capture worker")
    parser.add_argument("--check",action="store_true")
    run_worker(check_only=parser.parse_args().check)
