"""Read-only Facebook Page-post comments for posts belonging to the active workspace.

Fetches Page-authorized public/user comments (including replies with filter=stream).
Never sends Meta tokens or Meta pagination URLs to the browser. Nothing is stored
and this endpoint does not invoke the fictional scan pipeline.
"""
from typing import Annotated
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import get_settings
from .db import get_db
from .facebook import _workspace_context
from .facebook_service import MetaAPIError, graph_get, require_facebook_setup
from .models import SocialPost
from .posts import _selected_connection
from .posts_service import decrypt_page_token
from .video_stream import make_ticket, read_ticket, stream_video

router = APIRouter(prefix="/posts", tags=["facebook-comments"])
SessionDep = Annotated[Session, Depends(get_db)]

COMMENT_FIELDS = "id,message,created_time,from,attachment,permalink_url"
COMMENTS_PER_PAGE = 100


def _safe_url(value: object, domains: tuple[str, ...]) -> str | None:
    """Only expose HTTPS provider URLs, never credentials or Graph tokens."""
    if not isinstance(value, str) or not value or len(value) > 8192 or any(ord(ch) <= 32 or ord(ch) == 127 for ch in value) or "\\" in value:
        return None
    try:
        parsed = urlsplit(value)
        host = parsed.hostname or ""
        if (parsed.scheme != "https" or parsed.username or parsed.password
                or parsed.port not in (None, 443)
                or not any(host == d or host.endswith("." + d) for d in domains)
                or any(k.lower() in ("access_token", "appsecret_proof") for k in parse_qs(parsed.query))):
            return None
    except ValueError:
        return None
    return value


_META_CDN = ("fbcdn.net", "fbsbx.com")
_FACEBOOK = ("facebook.com",)
_GIF_CDN = ("giphy.com", "tenor.com")


def _video_source(value: object) -> str | None:
    url = _safe_url(value, _META_CDN)
    if url and urlsplit(url).path.lower().endswith((".mp4", ".webm", ".mov")):
        return url
    return None


def attachment_for_view(attachment, settings, workspace_id, connection_id, post_id):
    """Generate a view-only ticket; never persist it in ingestion metadata."""
    if not isinstance(attachment, dict):
        return attachment
    source = _video_source(attachment.get("source_url"))
    if attachment.get("media_type") == "video" and source:
        ticket = make_ticket(settings, workspace_id, connection_id, post_id, source)
        return {**attachment, "playback_url": f"/api/posts/{post_id}/video-stream?ticket={ticket}"}
    return attachment


def _gif_source(value: object) -> str | None:
    direct = _safe_url(value, _GIF_CDN)
    if direct:
        return direct
    wrapped = _safe_url(value, _FACEBOOK)
    if wrapped:
        parsed = urlsplit(wrapped)
        if parsed.hostname == "l.facebook.com" and parsed.path == "/l.php":
            return _safe_url(parse_qs(parsed.query).get("u", [None])[0], _GIF_CDN)
    return None


def _attachment_record(value: object) -> dict | None:
    if not isinstance(value, dict) or not value:
        return None
    kind = value.get("type")
    kind = kind[:100].lower() if isinstance(kind, str) else "unknown"
    media = value.get("media")
    media = media if isinstance(media, dict) else {}
    image = media.get("image")
    image = image if isinstance(image, dict) else {}
    target = value.get("target")
    target = target if isinstance(target, dict) else {}
    if "animated_image" in kind or kind == "gif":
        media_type = "gif"
    elif "video" in kind:
        media_type = "video"
    elif kind in ("photo", "image", "sticker"):
        media_type = "image"
    else:
        media_type = "unknown"
    preview = _safe_url(image.get("src"), _META_CDN + _GIF_CDN)
    link = _safe_url(value.get("url"), _FACEBOOK + _META_CDN + _GIF_CDN)
    target_link = _safe_url(target.get("url"), _FACEBOOK + _META_CDN + _GIF_CDN)
    source = None
    if media_type == "image":
        source = preview
    elif media_type == "gif":
        source = _gif_source(target.get("url")) or _gif_source(value.get("url"))
    elif media_type == "video":
        # A thumbnail or Facebook watch page is not a playable video.
        source = _safe_url(media.get("source"), _META_CDN)
    def dimension(key: str) -> int | None:
        n = image.get(key)
        return n if type(n) is int and 0 < n <= 100000 else None
    target_id = target.get("id")
    return {
        "provider_type": kind,
        "media_type": media_type,
        "preview_url": preview,
        "source_url": source,
        "target_url": target_link or link,
        "target_id": target_id if isinstance(target_id, str) and 0 < len(target_id) <= 128 else None,
        "width": dimension("width"),
        "height": dimension("height"),
    }


def _comment_record(value: object) -> dict | None:
    if not isinstance(value, dict):
        return None
    ident = value.get("id")
    if not isinstance(ident, str) or not ident or len(ident) > 128:
        return None
    author = value.get("from")
    name = author.get("name") if isinstance(author, dict) else None
    author_provider_id = author.get("id") if isinstance(author, dict) else None
    created = value.get("created_time")
    message = value.get("message")
    attachment = _attachment_record(value.get("attachment"))
    parent = value.get("parent")
    parent_id = parent.get("id") if isinstance(parent, dict) else None
    has_text = isinstance(message, str) and bool(message.strip())
    content_type = ("mixed" if has_text else attachment["media_type"]) if attachment else ("text" if has_text else "unknown")
    return {
        "id": ident,
        "message_present": "message" in value,
        "attachment_present": "attachment" in value and (value.get("attachment") is None or attachment is not None),
        "parent_present": "parent" in value and (parent is None or isinstance(parent_id, str)),
        "parent_provider_id": parent_id if isinstance(parent_id, str) and 0 < len(parent_id) <= 128 else None,
        "content_type": content_type,
        "attachment": attachment,
        "permalink": _safe_url(value.get("permalink_url"), _FACEBOOK),
        "message": message[:20000] if isinstance(message, str) else None,
        "created_time": created if isinstance(created, str) and len(created) <= 64 else None,
        "author_name": name[:200] if isinstance(name, str) else None,
        "author_provider_id": author_provider_id if isinstance(author_provider_id, str) and 0 < len(author_provider_id) <= 128 else None,
    }


def fetch_comment_batch(
    client: httpx.Client, settings, post_id: str, token: str, after: str | None = None, *, page_id: str | None = None, strict_paging: bool = False,
) -> dict:
    # post_id comes from our own SocialPost row, not an arbitrary Graph path.
    # A Page-owned post ID is numeric or pageId_postId; reject unexpected paths.
    import re
    if not re.fullmatch(r"[0-9]{1,32}(?:_[0-9]{1,32})?", post_id):
        raise MetaAPIError("Invalid Facebook Page post ID", 400)
    if after is not None and (not after or len(after) > 512):
        raise MetaAPIError("Invalid comment pagination cursor", 400)

    params: dict[str, str | int] = {
        "fields": COMMENT_FIELDS, "limit": COMMENTS_PER_PAGE, "filter": "stream",
    }
    # Optional until the Page token/Graph version is verified to support it.
    if getattr(settings, "facebook_comment_parent_field_enabled", False):
        params["fields"] = COMMENT_FIELDS + ",parent{id}"
    if after is not None:
        params["after"] = after
    try:
        data = graph_get(client, settings, f"{post_id}/comments", token, params=params, page_id=page_id or (post_id.split("_",1)[0] if "_" in post_id else None))
    except MetaAPIError as exc:
        if strict_paging and after and exc.provider_code == 100:
            raise MetaAPIError("Meta rejected continuation",400,cursor_rejected=True) from None
        raise
    items = data.get("data")
    if not isinstance(items, list):
        raise MetaAPIError("Meta returned an unexpected comment list", 502)

    comments = [record for item in items if (record := _comment_record(item)) is not None]
    paging = data.get("paging")
    next_cursor = None
    if isinstance(paging, dict) and paging.get("next"):
        cursors = paging.get("cursors")
        candidate = cursors.get("after") if isinstance(cursors, dict) else None
        if isinstance(candidate, str) and 0 < len(candidate) <= 512 and candidate != after:
            next_cursor = candidate
        elif strict_paging:
            raise MetaAPIError("Invalid or repeated Meta continuation",400,cursor_rejected=True)
    return {"comments": comments, "next_cursor": next_cursor}


@router.get("/{post_id}/comments")
def list_real_post_comments(
    post_id: UUID,
    request: Request,
    db: SessionDep,
    after: str | None = Query(default=None, min_length=1, max_length=512),
):
    _, workspace_id = _workspace_context(request, db)
    connection = _selected_connection(db, workspace_id)
    if connection is None or connection.status != "connected":
        raise HTTPException(409, "Connect and select an active Facebook Page first")
    if connection.is_demo:
        raise HTTPException(403, "Fictional demo posts have no real Facebook comments")
    if not connection.encrypted_token:
        raise HTTPException(409, "Reconnect your Facebook Page to read comments")

    post = db.scalar(
        select(SocialPost).where(
            SocialPost.id == post_id,
            SocialPost.workspace_id == workspace_id,
            SocialPost.connection_id == connection.id,
            SocialPost.is_demo.is_(False),
        )
    )
    if post is None:
        raise HTTPException(404, "Selected post not found for this Facebook Page")

    settings = get_settings()
    require_facebook_setup(settings)
    try:
        token = decrypt_page_token(connection.encrypted_token, settings)
    except ValueError:
        raise HTTPException(409, "Stored Page token cannot be read. Reconnect your Page.") from None

    try:
        with httpx.Client(timeout=15.0, follow_redirects=False) as client:
            batch = fetch_comment_batch(client, settings, post.provider_post_id, token, after, page_id=connection.provider_account_id)
    except MetaAPIError as exc:
        if exc.status == 403:
            raise HTTPException(
                403,
                "Meta denied access to comments. Check the Page's permissions, "
                "especially pages_read_user_content; then reconnect the Page.",
            ) from None
        raise HTTPException(exc.status, exc.detail) from None

    return {
        "post_id": str(post.id),
        "provider_post_id": post.provider_post_id,
        "is_demo": False,
        "comments": [
            {**{k: v for k, v in row.items() if k != "author_provider_id"},
             "attachment": attachment_for_view(row.get("attachment"), settings, workspace_id, connection.id, post.id)}
            for row in batch["comments"]
        ],
        "next_cursor": batch["next_cursor"],
        "has_more": batch["next_cursor"] is not None,
    }


@router.get("/{post_id}/video-stream")
def stream_comment_video(
    post_id: UUID, request: Request, db: SessionDep,
    ticket: str = Query(min_length=1, max_length=16000),
):
    _, workspace_id = _workspace_context(request, db)
    connection = _selected_connection(db, workspace_id)
    if connection is None or connection.status != "connected" or connection.is_demo or not connection.encrypted_token:
        raise HTTPException(403, "An authorized Facebook Page is required")
    post = db.scalar(select(SocialPost).where(
        SocialPost.id == post_id,
        SocialPost.workspace_id == workspace_id,
        SocialPost.connection_id == connection.id,
        SocialPost.is_demo.is_(False),
    ))
    if post is None:
        raise HTTPException(404, "Selected post not found")
    source = _video_source(read_ticket(get_settings(), ticket, workspace_id, connection.id, post_id))
    if not source:
        raise HTTPException(403, "Unsupported video source")
    # Release the database connection before a potentially slow media transfer.
    db.close()
    return stream_video(source, request.headers.get("range"))
