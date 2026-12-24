"""SS-044 exact-asset cleanup, explicitly invoked by a privacy operator.

No object-store I/O in DB transactions. Retirement is irreversible: a generation
is made unavailable before deletion, and that key is never assigned again.
The tombstone remains for retry/reconciliation of ambiguous or delayed writes.
This does not erase backups, versioned objects, evidence or provider data.
"""
from datetime import datetime, timezone
from uuid import UUID, uuid4
from sqlalchemy import select, text
from sqlalchemy.orm import Session
from .media_retention import review_asset
from .media_storage import PrivateStorage, StorageError, storage_configured, valid_object_key
from .models import Workspace, SocialConnection


def _claim(engine,workspace,connection,asset):
    with Session(engine) as db:
        # Same workspace lock as capture/reservation, connection changes and purge.
        ws=db.scalar(select(Workspace).where(Workspace.id==workspace).with_for_update())
        conn=db.scalar(select(SocialConnection).where(SocialConnection.id==connection,
            SocialConnection.workspace_id==workspace,SocialConnection.is_demo.is_(False)).with_for_update())
        if ws is None or conn is None or not conn.retention_days:
            return "blocked",None
        scope={"id":asset,"w":workspace,"c":connection}
        row=db.execute(text("""SELECT * FROM media_assets
            WHERE id=:id AND workspace_id=:w AND connection_id=:c FOR UPDATE"""),scope).mappings().one_or_none()
        if row is None or review_asset(db,workspace,connection,conn.retention_days,asset)!="operator_review":
            return "blocked",None
        if not valid_object_key(row["storage_key"],workspace,connection,row["sha256_hex"],asset):
            return "blocked",None
        now=datetime.now(timezone.utc)
        if row["cleanup_lease_until"] and row["cleanup_lease_until"]>now:
            return "not_due",None
        if row["cleanup_due_at"] and row["cleanup_due_at"]>now:
            return "not_due",None
        owner=uuid4().hex
        if row["status"] in ("reserved","ready"):
            # All references were checked under the locks. Retire occurrence
            # playback first; never fall back to a Meta source for this version.
            db.execute(text("""UPDATE comment_media SET capture_status='expired',capture_error='Retention expired',
                capture_lease_owner=NULL,capture_lease_until=NULL,source_url=NULL,storage_key=NULL,
                mime_type=NULL,file_size_bytes=NULL,sha256_hex=NULL
                WHERE asset_id=:id AND workspace_id=:w AND connection_id=:c"""),scope)
        leased=db.execute(text("""UPDATE media_assets SET status='retiring',
            cleanup_lease_owner=:owner,cleanup_lease_until=now()+interval '5 minutes',
            cleanup_attempts=cleanup_attempts+1,cleanup_error=NULL
            WHERE id=:id AND workspace_id=:w AND connection_id=:c RETURNING *"""),
            {**scope,"owner":owner}).mappings().one()
        result=dict(leased)
        db.commit()
        return "claimed",result


def _finish(engine,row,success):
    with Session(engine) as db:
        # Stale cleanup completion cannot change another generation or lease.
        params={"id":row["id"],"w":row["workspace_id"],"c":row["connection_id"],
            "owner":row["cleanup_lease_owner"],"status":"retired" if success else "retiring",
            "delay":86400 if success else min(3600,2**min(row["cleanup_attempts"],11)),
            "error":None if success else "Deletion not verified; retry or operator review required"}
        updated=db.execute(text("""UPDATE media_assets SET status=:status,
            cleanup_lease_owner=NULL,cleanup_lease_until=NULL,
            cleanup_due_at=now()+make_interval(secs=>:delay),
            cleanup_verified_at=CASE WHEN :status='retired' THEN now() ELSE NULL END,
            cleanup_error=:error
            WHERE id=:id AND workspace_id=:w AND connection_id=:c
              AND cleanup_lease_owner=:owner AND cleanup_lease_until>now()"""),params)
        db.commit()
        return updated.rowcount==1


def process_asset(engine,settings,workspace,connection,asset,*,storage_factory=PrivateStorage):
    if not settings.media_cleanup_enabled or not storage_configured(settings):
        return "disabled"
    outcome,row=_claim(engine,workspace,connection,asset)
    if row is None:
        return outcome
    try:
        storage_factory(settings).delete_verified(row["storage_key"],row["sha256_hex"],
                                                row["file_size_bytes"],row["mime_type"])
    except StorageError:
        _finish(engine,row,False)
        return "retry"
    return "retired" if _finish(engine,row,True) else "retry"


def process_due_page(engine,settings,workspace,connection,*,after=None,limit=10,storage_factory=PrivateStorage):
    """One bounded scan of a single approved connection; no implicit scheduler."""
    if not 1<=limit<=25:
        raise ValueError("Cleanup page size must be between 1 and 25")
    if not settings.media_cleanup_enabled or not storage_configured(settings):
        return {"status":"disabled","counts":{},"next_after_id":None,"has_more":False}
    with Session(engine) as db:
        ids=db.execute(text("""SELECT a.id FROM media_assets a
            JOIN social_connections c ON c.id=a.connection_id AND c.workspace_id=a.workspace_id
            WHERE a.workspace_id=:w AND a.connection_id=:c AND NOT c.is_demo AND c.retention_days IS NOT NULL
              AND (CAST(:after AS uuid) IS NULL OR a.id>CAST(:after AS uuid))
              AND (a.cleanup_due_at IS NULL OR a.cleanup_due_at<=now())
              AND (a.cleanup_lease_until IS NULL OR a.cleanup_lease_until<=now())
            ORDER BY a.id LIMIT :limit"""),{"w":workspace,"c":connection,"after":after,"limit":limit+1}).scalars().all()
    more=len(ids)>limit
    page=ids[:limit]
    counts={}
    for asset in page:
        outcome=process_asset(engine,settings,workspace,connection,asset,storage_factory=storage_factory)
        counts[outcome]=counts.get(outcome,0)+1
    return {"status":"scanned","counts":counts,
            "next_after_id":str(page[-1]) if more else None,"has_more":more}


if __name__=="__main__":
    import argparse
    from .config import get_settings
    from .db import get_engine
    parser=argparse.ArgumentParser(description="Review-approved retirement of one private media generation")
    parser.add_argument("--workspace",type=UUID,required=True)
    parser.add_argument("--connection",type=UUID,required=True)
    target=parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--asset",type=UUID)
    target.add_argument("--scan",action="store_true")
    parser.add_argument("--after",type=UUID)
    parser.add_argument("--limit",type=int,default=10,choices=range(1,26))
    parser.add_argument("--confirm",required=True)
    args=parser.parse_args()
    if args.confirm!="DELETE EXPIRED PRIVATE MEDIA":
        raise SystemExit("Exact operator confirmation required")
    if args.after is not None and not args.scan:
        parser.error("--after requires --scan")
    try:
        if args.scan:
            import json
            result=process_due_page(get_engine(),get_settings(),args.workspace,args.connection,after=args.after,limit=args.limit)
            print(json.dumps(result))
            if result["status"]!="scanned" or result["counts"].get("retry",0):
                raise SystemExit(1)
        else:
            result=process_asset(get_engine(),get_settings(),args.workspace,args.connection,args.asset)
            print(result)
            if result!="retired":
                raise SystemExit(1)
    except Exception:
        raise SystemExit("Private media cleanup could not be verified; review the operation") from None
