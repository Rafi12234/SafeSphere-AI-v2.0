"""Exact retained evidence media, full byte verification before private playback."""
from fastapi import HTTPException
from sqlalchemy import text
from starlette.responses import StreamingResponse,Response
from starlette.background import BackgroundTask
from . import evidence
from .ai_media_input import MediaSource,verified_bytes,valid_source
from .media_storage import PrivateStorage,StorageError
from .stored_media import parse_range,HEADERS

def source(db,w,c,case,item):
    if not evidence.case_row(db,w,c,case):return None
    rows,_=evidence.evidence_rows(db,w,c,case,limit=25)
    selected=next((r for r in rows if r["id"]==item and r["status"]=="available"),None)
    if not selected:return None
    m=selected["manifest"]["attachment"]
    if not m:return None
    row=db.execute(text("""SELECT a.id,a.storage_key,a.sha256_hex,a.file_size_bytes,a.mime_type,
        cm.id AS occurrence_id,cm.media_type,e.comment_id,e.content_version
        FROM evidence_items e JOIN comment_media cm ON cm.id=e.media_id
          AND cm.workspace_id=e.workspace_id AND cm.connection_id=e.connection_id AND cm.post_id=e.post_id
          AND cm.comment_id=e.comment_id AND cm.content_version=e.content_version
        JOIN media_assets a ON a.id=cm.asset_id AND a.workspace_id=cm.workspace_id AND a.connection_id=cm.connection_id
        WHERE e.id=:id AND e.case_id=:case AND e.workspace_id=:w AND e.connection_id=:c
          AND cm.capture_status='ready' AND cm.retention_until>now() AND NOT cm.is_demo AND a.status='ready'
          AND e.storage_key=a.storage_key AND cm.storage_key=a.storage_key AND cm.sha256_hex=a.sha256_hex
          AND cm.mime_type=a.mime_type AND cm.file_size_bytes=a.file_size_bytes"""),
        {"id":item,"case":case,"w":w,"c":c}).mappings().one_or_none()
    if not row or (m["asset_id"],m["occurrence_id"],m["sha256"],m["mime"],m["bytes"],m["kind"])!=(
        str(row["id"]),str(row["occurrence_id"]),row["sha256_hex"],row["mime_type"],row["file_size_bytes"],row["media_type"]):return None
    result=MediaSource(row["id"],row["occurrence_id"],w,c,row["comment_id"],row["content_version"],
        row["media_type"],row["storage_key"],row["sha256_hex"],row["file_size_bytes"],row["mime_type"])
    return result if valid_source(result) else None

def media_response(db,settings,actor,w,c,case,item,request):
    descriptor=source(db,w,c,case,item)
    if not descriptor:raise HTTPException(404,"Retained evidence media unavailable")
    try:selection=parse_range(request.headers.get("range"),descriptor.size)
    except ValueError:return Response(status_code=416,headers={**HEADERS,"Content-Range":f"bytes */{descriptor.size}"})
    db.commit()
    context=None;stream=None
    try:
        context=verified_bytes(PrivateStorage(settings),descriptor);stream=context.__enter__()
        evidence.lock_scope(db,w,c)
        if source(db,w,c,case,item)!=descriptor:raise ValueError("Evidence changed")
        evidence.audit(db,w,actor,"media_read",case,item_id=str(item),binary_sha256=descriptor.sha);db.commit()
    except (StorageError,ValueError,OSError):
        if stream is not None:context.__exit__(None,None,None)
        raise HTTPException(502,"Verified retained media unavailable") from None
    start,end=selection or (0,descriptor.size-1);length=end-start+1
    stream.seek(start);closed=False
    def close():
        nonlocal closed
        if not closed:closed=True;context.__exit__(None,None,None)
    def generate():
        remaining=length
        try:
            while remaining:
                chunk=stream.read(min(65536,remaining))
                if not chunk:break
                remaining-=len(chunk);yield chunk
        finally:close()
    headers={**HEADERS,"Content-Length":str(length)}
    if selection:headers["Content-Range"]=f"bytes {start}-{end}/{descriptor.size}"
    return StreamingResponse(generate(),media_type=descriptor.mime,status_code=206 if selection else 200,
        headers=headers,background=BackgroundTask(close))
