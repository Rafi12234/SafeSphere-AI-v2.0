"""Bounded page persistence, content versions and transactional outbox (SS-008).

Only a single active history job per post is allowed. Lock existing rows before
computing versions. Future webhook writers must use the same scope/version
locking protocol, not overwrite these rows independently.
"""
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
from urllib.parse import urlsplit, parse_qs
from uuid import uuid4

from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert

from .models import CommentVersion, OutboxEvent, PostSyncState, SocialAuthor, SocialComment


@dataclass
class PageCounts:
    new: int = 0
    changed: int = 0
    unchanged: int = 0
    # Exact committed versions for the batch boundary, including unchanged observations.
    members: list = field(default_factory=list)

    @property
    def observed(self):
        return self.new + self.changed + self.unchanged


def parse_time(value):
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def stable_media_ref(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = urlsplit(value)
        host = parsed.hostname or ""
        # CDN edge hosts and signing parameters may change without a content edit.
        if host == "fbcdn.net" or host.endswith(".fbcdn.net"):
            host = "fbcdn.net"
        # Retain only known resource identity query parameters, not signatures.
        query = parse_qs(parsed.query)
        identity = {key: query[key] for key in ("fbid", "id", "v") if key in query}
        return [host, parsed.path, identity]
    except ValueError:
        return None


def attachment_identity(value):
    if not isinstance(value, dict):
        return None
    target = value.get("target_id")
    return {
        "provider_type": value.get("provider_type"),
        "media_type": value.get("media_type"),
        "target_id": target,
        # A stable provider target takes precedence over rotating CDN paths.
        "resource": None if target else stable_media_ref(value.get("source_url") or value.get("preview_url") or value.get("target_url")),
    }


def snapshot(row):
    return {
        "text": row.comment_text,
        "content_type": row.content_type,
        "attachment": attachment_identity(row.attachment_metadata),
        "parent_provider_id": row.parent_provider_id,
        "source_status": row.source_status,
    }


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


def sync_state(db, job, now, *, checkpoint=False):
    values = dict(post_id=job.post_id, workspace_id=job.workspace_id,
                  connection_id=job.connection_id, last_job_id=job.id,
                  status="running" if job.status == "awaiting_analysis" else job.status,
                  last_error=job.last_error, updated_at=now)
    if job.sync_mode == "history":
        values["history_cursor"] = job.next_cursor
    if checkpoint:
        values["last_checkpoint_at"] = now
    if job.status == "completed":
        if job.sync_mode == "history":
            values["last_success_at"] = now
        else:
            values["last_window_success_at"] = now
    stmt = insert(PostSyncState).values(**values)
    db.execute(stmt.on_conflict_do_update(
        index_elements=[PostSyncState.post_id],
        set_={k: getattr(stmt.excluded, k) for k in values if k not in ("post_id", "workspace_id", "connection_id")},
        where=(PostSyncState.workspace_id == job.workspace_id) & (PostSyncState.connection_id == job.connection_id),
    ))


def _content_type(message, attachment):
    has_text = bool(isinstance(message, str) and message.strip())
    if isinstance(attachment, dict):
        kind = attachment.get("media_type")
        return "mixed" if has_text else kind if kind in ("image", "gif", "video") else "unknown"
    return "text" if has_text else "unknown"


def persist_page(db, job, comments, now):
    # Only the bounded page is resident; do not query/count the entire post.
    unique = {r["id"]: r for r in comments if isinstance(r, dict)
              and isinstance(r.get("id"), str) and 0 < len(r["id"]) <= 128}
    if len(comments) > 100:
        raise ValueError("Provider page exceeds configured maximum")
    counts = PageCounts()
    if not unique:
        return counts
    scope = dict(workspace_id=job.workspace_id, connection_id=job.connection_id, post_id=job.post_id)
    existing = {r.provider_comment_id: r for r in db.scalars(
        select(SocialComment).where(SocialComment.connection_id == job.connection_id,
            SocialComment.provider_comment_id.in_(list(unique))).with_for_update()
    ).all()}
    # Provider IDs are unique per connection. Never update another post or demo row.
    if any(r.workspace_id != job.workspace_id or r.post_id != job.post_id or r.is_demo for r in existing.values()):
        raise ValueError("Comment scope conflict")

    authors = {r["author_provider_id"]: r.get("author_name") for r in unique.values() if r.get("author_provider_id")}
    author_ids = {}
    if authors:
        stmt = insert(SocialAuthor).values([
            dict(workspace_id=job.workspace_id, connection_id=job.connection_id,
                 provider_author_id=pid, display_name=name, identity_quality="provider_id", is_demo=False)
            for pid, name in sorted(authors.items())
        ])
        author_ids = dict(db.execute(stmt.on_conflict_do_update(
            index_elements=[SocialAuthor.connection_id, SocialAuthor.provider_author_id],
            index_where=SocialAuthor.provider_author_id.is_not(None),
            set_={"display_name": func.coalesce(stmt.excluded.display_name, SocialAuthor.display_name)},
            where=(SocialAuthor.workspace_id == job.workspace_id) & (SocialAuthor.is_demo.is_(False)),
        ).returning(SocialAuthor.provider_author_id, SocialAuthor.id)).all())

    versions = []
    events = []
    source_hashes = {}

    def add_version(row, observed_at, *, emit):
        versions.append(dict(comment_id=row.id, version=row.current_version,
                             **scope, content_hash=row.content_hash,
                             snapshot=snapshot(row), observed_at=observed_at))
        if emit:
            events.append(dict(comment_id=row.id, content_version=row.current_version,
                               **scope, event_type="comment.version_available"))

    for pid, record in unique.items():
        row = existing.get(pid)
        is_new = row is None
        legacy = False
        if is_new:
            row = SocialComment(id=uuid4(), **scope, provider_comment_id=pid,
                                is_demo=False, current_version=0, source_status="available")
            db.add(row)
        else:
            legacy = row.current_version == 0
            if legacy:
                # Snapshot only what is genuinely already stored, not invented
                # historical edits. Emit only the final current version.
                row.current_version = 1
                row.content_hash = fingerprint(snapshot(row))
                add_version(row, row.captured_at or row.created_at or now, emit=False)
        old_hash = row.content_hash
        row.first_seen_at = row.first_seen_at or row.captured_at or now
        row.last_seen_at = now
        row.captured_at = now
        # Missing fields are unknown; explicit null is distinguishable.
        if record.get("message_present", "message" in record):
            row.comment_text = record.get("message")
        if record.get("attachment_present", "attachment" in record):
            row.attachment_metadata = record.get("attachment")
        if record.get("parent_present", "parent_provider_id" in record):
            parent = record.get("parent_provider_id")
            row.parent_provider_id = parent if isinstance(parent, str) and 0 < len(parent) <= 128 and parent != pid else None
            row.parent_comment_id = None
        if record.get("author_name") is not None:
            row.author_display_name = record["author_name"]
        if record.get("author_provider_id") in author_ids:
            row.author_id = author_ids[record["author_provider_id"]]
        row.permalink = record.get("permalink") or row.permalink
        row.published_at = parse_time(record.get("created_time")) or row.published_at
        row.content_type = _content_type(row.comment_text, row.attachment_metadata)
        row.source_status = "available"
        new_hash = fingerprint(snapshot(row))
        if is_new or new_hash != old_hash:
            row.current_version += 1
            row.content_hash = new_hash
            add_version(row, now, emit=True)
            if is_new:
                counts.new += 1
            else:
                counts.changed += 1
        else:
            counts.unchanged += 1
            if legacy:
                events.append(dict(comment_id=row.id, content_version=row.current_version,
                                   **scope, event_type="comment.version_available"))

        counts.members.append((row.id, row.current_version, snapshot(row)))
        source = row.attachment_metadata.get("source_url") if isinstance(row.attachment_metadata,dict) else None
        source_hashes[row.id] = hashlib.sha256(source.encode()).hexdigest() if isinstance(source,str) and source else None

    db.flush()
    # Resolve both children in this page and children whose parent arrives later.
    # The scoped FK and explicit post/tenant conditions prevent cross-post links.
    # No identity inference: only exact parent IDs actually returned by Meta.
    for selector in ("child.provider_comment_id", "child.parent_provider_id"):
        db.execute(text("""
            UPDATE social_comments child SET parent_comment_id=parent.id
            FROM social_comments parent
            WHERE child.workspace_id=:workspace_id AND child.connection_id=:connection_id
              AND child.post_id=:post_id AND NOT child.is_demo AND NOT parent.is_demo
              AND parent.workspace_id=child.workspace_id AND parent.connection_id=child.connection_id
              AND parent.post_id=child.post_id AND parent.provider_comment_id=child.parent_provider_id
              AND child.id<>parent.id AND child.parent_comment_id IS DISTINCT FROM parent.id
              AND """ + selector + " = ANY(:ids)"), {**scope, "ids": list(unique)})
    if versions:
        db.execute(insert(CommentVersion).values(versions))
    if events:
        db.execute(insert(OutboxEvent).values(events))
    # Current version occurrence is created transactionally even if capture is disabled.
    # No copied signed URL: capture may only use current exact-version metadata.
    media_rows = [{**scope,"id":cid,"v":version,"kind":snap["attachment"]["media_type"],"source_hash":source_hashes[cid]}
                  for cid,version,snap in counts.members if isinstance(snap.get("attachment"),dict)
                  and snap["attachment"].get("media_type") in ("image","gif","video")]
    if media_rows:
        db.execute(text("""INSERT INTO comment_media(workspace_id,connection_id,post_id,comment_id,content_version,media_type,capture_status,source_fingerprint)
            VALUES (:workspace_id,:connection_id,:post_id,:id,:v,:kind,'pending',:source_hash)
            ON CONFLICT(comment_id,content_version) WHERE content_version IS NOT NULL DO UPDATE SET
                source_fingerprint=excluded.source_fingerprint,
                capture_status=CASE WHEN comment_media.capture_status='unavailable' THEN 'pending' ELSE comment_media.capture_status END,
                capture_attempts=CASE WHEN comment_media.capture_status='unavailable' THEN 0 ELSE comment_media.capture_attempts END,
                capture_due_at=CASE WHEN comment_media.capture_status='unavailable' THEN now() ELSE comment_media.capture_due_at END,
                capture_error=CASE WHEN comment_media.capture_status='unavailable' THEN NULL ELSE comment_media.capture_error END
            WHERE comment_media.capture_status IN ('pending','unavailable') AND excluded.source_fingerprint IS NOT NULL
              AND comment_media.source_fingerprint IS DISTINCT FROM excluded.source_fingerprint"""),media_rows)
    return counts
