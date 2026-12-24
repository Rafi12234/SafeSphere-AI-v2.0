"""SS-045 authenticated exact-version private media playback.

No client-provided URL/object key, no public bucket or redirects, no provider
fetch for stored assets. Existing source fallback is explicitly temporary.
"""
import re
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter,Depends,HTTPException,Request
from sqlalchemy import text
from sqlalchemy.orm import Session
from starlette.background import BackgroundTask
from starlette.responses import Response,StreamingResponse

from .config import get_settings
from .db import get_db
from .facebook import _workspace_context
from .posts import _selected_connection
from .comments import attachment_for_view
from .media_storage import PrivateStorage,StorageError,valid_object_key,storage_configured

router=APIRouter(prefix="/media",tags=["private-media"])
SessionDep=Annotated[Session,Depends(get_db)]
MIME_TYPES={"image/jpeg","image/png","image/webp","image/gif","video/mp4","video/webm"}
MAX_SIZE=104857600
HEADERS={"Cache-Control":"private, no-store","X-Content-Type-Options":"nosniff","Accept-Ranges":"bytes",
         "Content-Disposition":"inline","Cross-Origin-Resource-Policy":"same-origin"}

def parse_range(value,size):
    if not value:
        return None
    match=re.fullmatch(r"bytes=([0-9]{1,12})-([0-9]{0,12})",value)
    if match:
        start=int(match[1])
        end=min(int(match[2]),size-1) if match[2] else size-1
        if 0<=start<=end<size:
            return start,end
    else:
        suffix=re.fullmatch(r"bytes=-([0-9]{1,12})",value)
        if suffix and int(suffix[1])>0:
            return max(0,size-int(suffix[1])),size-1
    raise ValueError("Unsupported byte range")

# Each LATERAL lookup is correlated to a requested primary key or exact-version
# key. LIMIT prevents flattening into an unbounded join against the full
# social_comments table when media rows are sparse at large post cardinalities.
PAGE_MEDIA_SQL = """
    SELECT m.id,m.comment_id,m.content_version,m.capture_status,
        (m.capture_status='ready' AND a.status='ready' AND m.retention_until>now()
          AND m.storage_key=a.storage_key AND m.sha256_hex=a.sha256_hex
          AND m.mime_type=a.mime_type AND m.file_size_bytes=a.file_size_bytes) AS available
    FROM unnest(CAST(:ids AS uuid[])) AS requested(comment_id)
    JOIN LATERAL (
        SELECT c.id,c.current_version FROM social_comments c
        WHERE c.id=requested.comment_id
          AND c.workspace_id=:w AND c.connection_id=:c AND c.post_id=:p
          AND NOT c.is_demo AND c.source_status='available'
        LIMIT 1
    ) c ON true
    JOIN LATERAL (
        SELECT m.* FROM comment_media m
        WHERE m.comment_id=c.id AND m.content_version=c.current_version
          AND m.workspace_id=:w AND m.connection_id=:c AND m.post_id=:p
          AND NOT m.is_demo
        LIMIT 1
    ) m ON true
    LEFT JOIN LATERAL (
        SELECT a.* FROM media_assets a
        WHERE a.id=m.asset_id AND a.workspace_id=m.workspace_id
          AND a.connection_id=m.connection_id
        LIMIT 1
    ) a ON true
"""


def page_media(db,workspace,connection,post,comments):
    ids=list(dict.fromkeys(c.id for c in comments if c.attachment_metadata))
    if not ids:
        return {}
    rows=db.execute(text(PAGE_MEDIA_SQL),
        {"w":workspace,"c":connection,"p":post,"ids":ids}).mappings().all()
    return {row["comment_id"]:dict(row) for row in rows}


def view_attachment(comment,media,settings,workspace,connection,post):
    attachment=comment.attachment_metadata
    if not isinstance(attachment,dict):
        return attachment
    state=media.get(comment.id)
    if state and state["capture_status"] in ("ready","expired"):
        # Never silently go back to Meta after a captured object expires or
        # storage is disabled; show unavailable and the explicit original link.
        available=bool(state["available"] and storage_configured(settings))
        url=f"/api/media/{state['id']}/content" if available else None
        return {**attachment,"source_url":url,"preview_url":url if attachment.get("media_type")!="video" else None,
                "playback_url":url if attachment.get("media_type")=="video" else None,
                "capture_status":"ready" if available else "unavailable","stored_media":available}
    return {**attachment_for_view(attachment,settings,workspace,connection,post),
            "capture_status":state["capture_status"] if state else "not_captured","stored_media":False}

@router.get("/{media_id}/content")
def content(media_id:UUID,request:Request,db:SessionDep):
    _,workspace=_workspace_context(request,db)
    connection=_selected_connection(db,workspace)
    if connection is None or connection.status!="connected" or connection.is_demo or not connection.encrypted_token:
        raise HTTPException(404,"Stored media unavailable")
    row=db.execute(text("""SELECT a.id,a.storage_key,a.sha256_hex,a.mime_type,a.file_size_bytes
        FROM comment_media m JOIN media_assets a ON a.id=m.asset_id AND a.workspace_id=m.workspace_id AND a.connection_id=m.connection_id
        JOIN social_comments c ON c.id=m.comment_id AND c.current_version=m.content_version
          AND c.workspace_id=m.workspace_id AND c.connection_id=m.connection_id AND c.post_id=m.post_id
        WHERE m.id=:id AND m.workspace_id=:w AND m.connection_id=:c AND NOT m.is_demo AND NOT c.is_demo
          AND c.source_status='available' AND m.capture_status='ready' AND a.status='ready' AND m.retention_until>now()
          AND m.storage_key=a.storage_key AND m.sha256_hex=a.sha256_hex AND m.mime_type=a.mime_type
          AND m.file_size_bytes=a.file_size_bytes"""),{"id":media_id,"w":workspace,"c":connection.id}).mappings().one_or_none()
    if row is None:
        raise HTTPException(404,"Stored media unavailable")
    asset=dict(row)
    size=asset["file_size_bytes"]
    if (not 0<size<=MAX_SIZE or asset["mime_type"] not in MIME_TYPES
            or not valid_object_key(asset["storage_key"],workspace,connection.id,asset["sha256_hex"],asset["id"])):
        raise HTTPException(404,"Stored media unavailable")
    try:
        selection=parse_range(request.headers.get("range"),size)
    except ValueError:
        return Response(status_code=416,headers={**HEADERS,"Content-Range":f"bytes */{size}"})
    settings=get_settings()
    if not storage_configured(settings):
        raise HTTPException(503,"Private media storage unavailable")
    db.close()
    try:
        body=PrivateStorage(settings).open_verified(asset["storage_key"],asset["sha256_hex"],size,asset["mime_type"],selection)
    except StorageError:
        raise HTTPException(502,"Stored media could not be retrieved") from None
    length=size if selection is None else selection[1]-selection[0]+1
    headers={**HEADERS,"Content-Length":str(length)}
    if selection:
        headers["Content-Range"]=f"bytes {selection[0]}-{selection[1]}/{size}"
    def chunks():
        remaining=length
        try:
            while remaining:
                chunk=body.read(min(65536,remaining))
                if not chunk or len(chunk)>remaining:
                    raise RuntimeError("Stored media stream interrupted")
                remaining-=len(chunk)
                yield chunk
        except Exception:
            raise RuntimeError("Stored media stream interrupted") from None
        finally:
            body.close()
    return StreamingResponse(chunks(),status_code=206 if selection else 200,media_type=asset["mime_type"],
                             headers=headers,background=BackgroundTask(body.close))
