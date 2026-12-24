"""Explicit, permission-gated author metadata; never infer a global identity."""
from datetime import datetime, timedelta, timezone
import re
from typing import Annotated
from urllib.parse import urlsplit, parse_qs
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .comments import _safe_url, _META_CDN
from .config import get_settings
from .db import get_db
from .facebook import _workspace_context, _audit
from .facebook_service import MetaAPIError, graph_get, require_facebook_setup
from .models import SocialAuthor, SocialComment, SocialConnection, Workspace
from .posts import _selected_connection
from .posts_service import decrypt_page_token

router = APIRouter(prefix="/authors", tags=["scoped-author-metadata"])
SessionDep = Annotated[Session, Depends(get_db)]
NUMERIC = re.compile(r"[0-9]{1,32}")
VANITY = re.compile(r"[A-Za-z0-9.]{1,100}")
RESERVED = {"me","pages","groups","watch","reel","reels","photo","photos","share","login","settings","home","marketplace","events","help","profile.php","people","stories"}
SUCCESS_TTL = timedelta(hours=24)
RETRY_TTL = timedelta(minutes=15)


def normalize_manual_url(value):
    if not isinstance(value, str) or len(value) > 512 or any(ord(ch) <= 32 or ord(ch) == 127 for ch in value):
        raise ValueError("Invalid profile URL")
    try:
        parsed = urlsplit(value)
        if (parsed.scheme != "https" or parsed.hostname not in ("facebook.com","www.facebook.com","m.facebook.com")
                or parsed.username or parsed.password or parsed.port not in (None,443) or parsed.fragment):
            raise ValueError
        path = parsed.path.strip("/")
        query = parse_qs(parsed.query, keep_blank_values=True)
        if path == "profile.php" and set(query) == {"id"} and len(query["id"]) == 1 and NUMERIC.fullmatch(query["id"][0]):
            return "https://www.facebook.com/profile.php?id=" + query["id"][0]
        if not query and VANITY.fullmatch(path) and path.lower() not in RESERVED and path not in (".",".."):
            return "https://www.facebook.com/" + path
    except ValueError:
        pass
    raise ValueError("Supply a Facebook profile URL, not a share, post or redirect link")


def author_view(author, now=None):
    if author is None:
        return None
    now = now or datetime.now(timezone.utc)
    fresh = author.profile_expires_at is not None and author.profile_expires_at > now
    return {
        "id": str(author.id),
        "identity_quality": author.identity_quality,
        "profile_status": author.profile_status if fresh else ("stale" if author.profile_checked_at else "not_requested"),
        "avatar_url": _safe_url(author.avatar_url, _META_CDN) if fresh and author.profile_status == "available" else None,
        "profile_checked_at": author.profile_checked_at.isoformat() if author.profile_checked_at else None,
        "manual_profile_url": author.manual_profile_url,
        "manual_profile_provenance": "workspace_user_supplied_unverified" if author.manual_profile_url else None,
        "manual_profile_recorded_at": author.manual_profile_recorded_at.isoformat() if author.manual_profile_recorded_at else None,
    }


def scoped_author(request, db, author_id, *, manage=False, lock=False):
    user, workspace = _workspace_context(request, db, manage=manage)
    if lock:
        db.execute(select(Workspace).where(Workspace.id == workspace).with_for_update()).scalar_one()
    conn = _selected_connection(db, workspace)
    if conn is None or conn.is_demo or conn.status != "connected" or not conn.encrypted_token:
        raise HTTPException(404, "Author not found for active authorized Page")
    stmt = select(SocialAuthor).where(SocialAuthor.id == author_id,
        SocialAuthor.workspace_id == workspace, SocialAuthor.connection_id == conn.id,
        SocialAuthor.is_demo.is_(False), SocialAuthor.identity_quality == "provider_id",
        SocialAuthor.provider_author_id.is_not(None),
        select(SocialComment.id).where(SocialComment.author_id == SocialAuthor.id,
            SocialComment.workspace_id == workspace, SocialComment.connection_id == conn.id,
            SocialComment.is_demo.is_(False)).exists())
    if lock:
        stmt = stmt.with_for_update()
    author = db.scalar(stmt)
    if author is None:
        raise HTTPException(404, "Author not found for active authorized Page")
    return user, workspace, conn, author


class ManualLink(BaseModel):
    url: str | None = Field(default=None, max_length=512)
    attested: bool = False


@router.get("/{author_id}")
def get_author(author_id: UUID, request: Request, db: SessionDep):
    _, _, _, author = scoped_author(request, db, author_id)
    return {"author": author_view(author), "enrichment_enabled": get_settings().facebook_author_enrichment_enabled}


@router.put("/{author_id}/manual-profile")
def record_manual_profile(author_id: UUID, payload: ManualLink, request: Request, db: SessionDep):
    user, workspace, _, author = scoped_author(request, db, author_id, manage=True, lock=True)
    if payload.url:
        if not payload.attested:
            raise HTTPException(422, "Attest that this is a manually supplied link; it is not a verified identity")
        try:
            url = normalize_manual_url(payload.url)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        author.manual_profile_url = url
        author.manual_profile_recorded_by = user
        author.manual_profile_recorded_at = datetime.now(timezone.utc)
    else:
        author.manual_profile_url = None
        author.manual_profile_recorded_by = None
        author.manual_profile_recorded_at = None
    _audit(db, workspace, user, "facebook.author_manual_link_changed")
    db.commit()
    return {"author": author_view(author)}


@router.post("/{author_id}/refresh")
def refresh_author(author_id: UUID, request: Request, db: SessionDep):
    settings = get_settings()
    user, workspace, conn, author = scoped_author(request, db, author_id, manage=True, lock=True)
    if not settings.facebook_author_enrichment_enabled:
        raise HTTPException(503, "Author enrichment is disabled pending provider permission and privacy review")
    if "pages_read_user_content" not in (conn.granted_scopes or []):
        raise HTTPException(403, "Required Page permission has not been verified")
    provider_id = author.provider_author_id
    if not NUMERIC.fullmatch(provider_id or ""):
        raise HTTPException(422, "Provider author ID is not usable for metadata lookup")
    now = datetime.now(timezone.utc)
    if author.profile_expires_at and author.profile_expires_at > now:
        return {"author": author_view(author, now), "cached": True}
    require_facebook_setup(settings)
    credential = conn.encrypted_token
    conn_id = conn.id
    # Reserve a cooldown before releasing the DB transaction; concurrent clicks
    # cannot fan out into duplicate Graph calls. No lock held across network I/O.
    author.profile_checked_at = now
    author.profile_expires_at = now + RETRY_TTL
    author.profile_status = "checking"
    db.commit()
    result = None
    status = "retry"
    try:
        token = decrypt_page_token(credential, settings)
        with httpx.Client(timeout=15, follow_redirects=False) as client:
            data = graph_get(client, settings, provider_id, token, params={"fields": "id,picture"}, page_id=conn.provider_account_id)
        # A different ID is never treated as a match. Names from comment records
        # remain the source of display names; only optional avatar is enriched.
        if data.get("id") == provider_id:
            picture = data.get("picture")
            picture = picture.get("data") if isinstance(picture, dict) else None
            if isinstance(picture, dict) and not picture.get("is_silhouette"):
                result = _safe_url(picture.get("url"), _META_CDN)
            status = "available" if result else "unavailable"
        else:
            status = "unavailable"
    except MetaAPIError as exc:
        status = "unavailable" if exc.status in (400,403,404) else "retry"
    except (ValueError,httpx.RequestError):
        status = "retry"
    # Recheck both active session/workspace and same authorized credential.
    _, _, current_conn, current = scoped_author(request, db, author_id, manage=True, lock=True)
    if current_conn.id != conn_id or current_conn.encrypted_token != credential or current.profile_checked_at != now:
        raise HTTPException(409, "Page authorization changed during metadata refresh")
    current.avatar_url = result
    current.profile_status = status
    current.profile_expires_at = now + (SUCCESS_TTL if status in ("available","unavailable") else RETRY_TTL)
    _audit(db, workspace, user, "facebook.author_metadata_checked")
    db.commit()
    return {"author": author_view(current), "cached": False}
