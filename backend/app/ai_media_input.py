"""SS-019 private media input foundation, not a decoder or classifier.

Read the immutable current occurrence, verify all bytes in a bounded private
temporary file, then recheck the lease/source/authorization before use.
No external CDN access or provider requests. A future isolated decoder and
adapter must revalidate the descriptor at dispatch and settlement.
"""
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
import tempfile
import time
from uuid import UUID
from sqlalchemy import text
from sqlalchemy.orm import Session
from .media_download import MAX_BYTES,detect_mime,MediaUnavailable
from .media_storage import PrivateStorage,StorageError,valid_object_key
from .processing_queue import _lock_task

MIMES={"image":{"image/jpeg","image/png","image/webp"},"gif":{"image/gif"},"video":{"video/mp4","video/webm"}}
READ_SECONDS=90

@dataclass(frozen=True)
class MediaSource:
    asset_id: UUID
    occurrence_id: UUID
    workspace_id: UUID
    connection_id: UUID
    comment_id: UUID
    content_version: int
    kind: str
    storage_key: str
    sha: str
    size: int
    mime: str

def load_source(db,task,*,lock=False,completion=False):
    kind=task["pool"]
    if kind not in MIMES or not task.get("batch_id"):
        return None
    row=db.execute(text("""SELECT a.id AS asset_id,m.id AS occurrence_id,a.storage_key,
          a.sha256_hex,a.file_size_bytes,a.mime_type
        FROM comment_media m JOIN media_assets a ON a.id=m.asset_id
          AND a.workspace_id=m.workspace_id AND a.connection_id=m.connection_id
        JOIN social_comments c ON c.id=m.comment_id AND c.current_version=m.content_version
          AND c.workspace_id=m.workspace_id AND c.connection_id=m.connection_id AND c.post_id=m.post_id
        JOIN social_connections sc ON sc.id=m.connection_id AND sc.workspace_id=m.workspace_id
        JOIN analysis_batches b ON b.id=:batch_id AND b.workspace_id=m.workspace_id
          AND b.connection_id=m.connection_id AND b.post_id=m.post_id
        JOIN analysis_runs r ON r.job_id=b.job_id
        JOIN analysis_run_current cur ON cur.job_id=r.job_id AND cur.comment_id=m.comment_id
          AND cur.content_version=m.content_version AND cur.owner_batch_id=b.id
        WHERE m.comment_id=:comment_id AND m.content_version=:content_version
          AND m.workspace_id=:workspace_id AND m.connection_id=:connection_id AND m.post_id=:post_id
          AND m.media_type=:pool AND c.attachment_metadata->>'media_type'=:pool
          AND NOT m.is_demo AND NOT c.is_demo AND c.source_status='available'
          AND sc.retention_days IS NOT NULL AND m.retention_until>now()
          AND m.capture_status='ready' AND a.status='ready'
          AND m.storage_key=a.storage_key AND m.sha256_hex=a.sha256_hex
          AND m.mime_type=a.mime_type AND m.file_size_bytes=a.file_size_bytes
          AND r.profile='real' AND (:completion OR (b.status='open' AND r.status='active' AND r.budget_approved))"""
          +(" FOR SHARE OF m,a,c,sc" if lock else "")),{**task,"completion":completion}).mappings().one_or_none()
    if row is None:
        return None
    source=MediaSource(row["asset_id"],row["occurrence_id"],task["workspace_id"],task["connection_id"],
        task["comment_id"],task["content_version"],kind,row["storage_key"],row["sha256_hex"],row["file_size_bytes"],row["mime_type"])
    return source if valid_source(source) else None

def valid_source(source):
    return (source.kind in MIMES and type(source.size) is int and 0<source.size<=MAX_BYTES[source.kind]
        and source.mime in MIMES[source.kind]
        and valid_object_key(source.storage_key,source.workspace_id,source.connection_id,source.sha,source.asset_id))

@contextmanager
def verified_bytes(store,source):
    """Container magic is not a decoder or malware verdict. Verify full hash."""
    if not valid_source(source):
        raise StorageError("Invalid media input descriptor")
    started=time.monotonic()
    body=store.open_verified(source.storage_key,source.sha,source.size,source.mime)
    try:
        with tempfile.TemporaryFile(mode="w+b") as tmp:
            count=0
            hasher=sha256()
            prefix=b""
            while count<source.size:
                if time.monotonic()-started>READ_SECONDS:
                    raise StorageError("Media input deadline exceeded")
                chunk=body.read(min(65536,source.size-count))
                if not chunk or len(chunk)>source.size-count:
                    raise StorageError("Incomplete media input")
                count+=len(chunk)
                hasher.update(chunk)
                prefix=(prefix+chunk)[:32]
                tmp.write(chunk)
            if body.read(1) or time.monotonic()-started>READ_SECONDS or hasher.hexdigest()!=source.sha:
                raise StorageError("Media input integrity mismatch")
            try:
                if detect_mime(source.kind,prefix,source.mime)!=source.mime:
                    raise StorageError("Media input type mismatch")
            except MediaUnavailable:
                raise StorageError("Media input type mismatch") from None
            tmp.seek(0)
            yield tmp
    finally:
        body.close()

def current_source(engine,task_id,owner):
    with Session(engine) as db:
        task=_lock_task(db,task_id,owner)
        return load_source(db,task,lock=True) if task else None

@contextmanager
def prepare_media_source(engine,settings,task_id,owner,*,storage_factory=PrivateStorage):
    source=current_source(engine,task_id,owner)
    if source is None:
        raise StorageError("Current authorized media unavailable")
    with verified_bytes(storage_factory(settings),source) as stream:
        if current_source(engine,task_id,owner)!=source:
            raise StorageError("Media source or authorization changed")
        yield source,stream
