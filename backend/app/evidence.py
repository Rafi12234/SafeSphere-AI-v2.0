"""SS-022 bounded, immutable snapshots of selected real incident evidence."""
from datetime import datetime,timezone,timedelta
import json
from urllib.parse import urlsplit,urlunsplit,parse_qsl,urlencode
from sqlalchemy import text,select
from .models import Workspace,SocialConnection,AuditLog
from .processing_queue import _authorized
from .ai_incidents import latest_candidate
from .ai_results import digest
from .comment_versions import fingerprint
from .media_storage import valid_object_key

def permalink(value):
    if not isinstance(value,str) or len(value)>2048:
        return None
    try:
        p=urlsplit(value)
        if p.scheme!="https" or p.hostname not in ("facebook.com","www.facebook.com","m.facebook.com") or p.username or p.password or p.port not in (None,443):
            return None
        query=urlencode([(k,v) for k,v in parse_qsl(p.query,max_num_fields=30)
            if k in ("id","fbid","story_fbid","comment_id","reply_comment_id","v") and v.isascii() and v.replace("_","").isalnum() and len(v)<=128])
        return urlunsplit(("https",p.hostname,p.path,query,""))
    except ValueError:
        return None

def stamp(value):
    return value.astimezone(timezone.utc).isoformat() if value else None

def audit(db,w,actor,kind,case,**meta):
    db.add(AuditLog(workspace_id=w,actor_user_id=actor,event_type="evidence."+kind,
        object_type="evidence_case",object_id=case,metadata_json=meta))

def lock_scope(db,w,c):
    ws=db.scalar(select(Workspace).where(Workspace.id==w).with_for_update())
    conn=db.scalar(select(SocialConnection).where(SocialConnection.id==c).with_for_update())
    if ws is None or ws.status!="active" or not _authorized(conn,w) or not conn.retention_days:
        raise ValueError("Authorized Page and retention policy required")
    return conn

def _capture(db,w,c,group,choice,days,now):
    params={"w":w,"c":c,"g":group,"id":choice["comment_id"],"v":choice["content_version"],"r":choice["result_id"]}
    member=db.execute(text("""SELECT * FROM ai_incident_members WHERE group_id=:g AND workspace_id=:w
        AND connection_id=:c AND comment_id=:id AND content_version=:v AND result_id=:r"""),params).mappings().one_or_none()
    if not member:
        raise ValueError("Selected evidence changed or is outside this incident")
    candidate=latest_candidate(db,dict(member))
    if candidate is None or candidate["result_id"]!=member["result_id"] or candidate["job"]!=member["job_id"]:
        raise ValueError("Selected assessment is no longer current")
    row=db.execute(text("""SELECT sc.provider_comment_id,sc.author_display_name,sc.parent_provider_id,
        sc.published_at,sc.captured_at,sc.first_seen_at,sc.created_at,sc.permalink,sc.content_hash,
        cv.snapshot,cv.content_hash AS version_hash,cv.observed_at,
        sp.provider_post_id,sp.caption,sp.permalink AS post_permalink,
        a.provider_author_id,a.manual_profile_url,a.manual_profile_recorded_at,
        par.comment_text AS parent_text,par.current_version AS parent_version
        FROM social_comments sc JOIN comment_versions cv ON cv.comment_id=sc.id AND cv.version=sc.current_version
          AND cv.workspace_id=sc.workspace_id AND cv.connection_id=sc.connection_id AND cv.post_id=sc.post_id
        JOIN social_posts sp ON sp.id=sc.post_id AND sp.workspace_id=sc.workspace_id AND sp.connection_id=sc.connection_id
        LEFT JOIN social_authors a ON a.id=sc.author_id AND a.workspace_id=sc.workspace_id AND a.connection_id=sc.connection_id
          AND a.identity_quality='provider_id' AND NOT a.is_demo
        LEFT JOIN social_comments par ON par.id=sc.parent_comment_id AND par.workspace_id=sc.workspace_id AND par.connection_id=sc.connection_id
          AND par.post_id=sc.post_id AND NOT par.is_demo AND par.source_status='available'
        WHERE sc.id=:id AND sc.workspace_id=:w AND sc.connection_id=:c AND sc.current_version=:v
          AND sc.source_status='available' AND NOT sc.is_demo AND NOT sp.is_demo FOR SHARE OF sc,cv,sp"""),params).mappings().one()
    if fingerprint(row["snapshot"])!=row["version_hash"] or row["content_hash"]!=row["version_hash"]:
        raise ValueError("Source snapshot integrity mismatch")
    expiry=(row["observed_at"]+timedelta(days=days))
    if expiry<=now:
        raise ValueError("Source retention elapsed")
    media=db.execute(text("""SELECT m.id,m.retention_until,m.media_type,a.id AS asset_id,a.sha256_hex,a.storage_key,a.mime_type,a.file_size_bytes
        FROM comment_media m JOIN media_assets a ON a.id=m.asset_id AND a.workspace_id=m.workspace_id AND a.connection_id=m.connection_id
        WHERE m.comment_id=:id AND m.content_version=:v AND m.workspace_id=:w AND m.connection_id=:c
          AND NOT m.is_demo AND m.capture_status='ready' AND a.status='ready' AND m.retention_until>now()
          AND m.storage_key=a.storage_key AND m.sha256_hex=a.sha256_hex AND m.mime_type=a.mime_type
          AND m.file_size_bytes=a.file_size_bytes FOR SHARE OF m,a"""),params).mappings().one_or_none()
    attachment=None
    if media:
        if not valid_object_key(media["storage_key"],w,c,media["sha256_hex"],media["asset_id"]):
            raise ValueError("Invalid media descriptor")
        expiry=min(expiry,media["retention_until"])
        attachment={"occurrence_id":str(media["id"]),"asset_id":str(media["asset_id"]),"sha256":media["sha256_hex"],
            "mime":media["mime_type"],"bytes":media["file_size_bytes"],"kind":media["media_type"],
            "provenance":"retained_platform_rendition; binary hash recorded at capture"}
    manifest={"schema":"ss-evidence-v1","comment_id":str(member["comment_id"]),"post_id":str(member["post_id"]),
        "content_version":member["content_version"],"source_hash":row["version_hash"],
        "provider_comment_id":row["provider_comment_id"],"provider_post_id":row["provider_post_id"],
        "text":row["snapshot"]["text"],"content_type":row["snapshot"]["content_type"],
        "permalink":permalink(row["permalink"]),"post_permalink":permalink(row["post_permalink"]),
        "author_display_name":row["author_display_name"],"scoped_provider_author_id":row["provider_author_id"],
        "manual_profile_url":permalink(row["manual_profile_url"]),"manual_profile_recorded_at":stamp(row["manual_profile_recorded_at"]),
        "parent_provider_id":row["parent_provider_id"],"parent_text":row["parent_text"],"parent_version":row["parent_version"],
        "post_caption":row["caption"],"context_provenance":"stored_context_at_selection; not historical reconstruction",
        "published_at":stamp(row["published_at"]),"source_observed_at":stamp(row["observed_at"]),
        "selected_at":stamp(now),"retention_until":stamp(expiry),"attachment":attachment,
        "attachment_status":"retained" if attachment else "unavailable" if row["snapshot"]["attachment"] else "not_applicable",
        "assessment":{"result_id":str(member["result_id"]),"stage":member["stage"],"job_id":str(member["job_id"]),
            "payload":candidate["payload"]},"limitations":"AI assessment is not original evidence or legal finding; hash is integrity, not authenticity."}
    if len(json.dumps(manifest,ensure_ascii=False).encode())>240000:
        raise ValueError("Evidence snapshot exceeds bound")
    return member,manifest,media,expiry

def create_case(db,w,c,actor,request,*,unreviewed_draft=False,commit=True):
    conn=lock_scope(db,w,c)
    req_hash=digest(request)
    previous=db.execute(text("""SELECT id,request_hash FROM evidence_cases WHERE workspace_id=:w AND connection_id=:c AND request_id=:req"""),
        {"w":w,"c":c,"req":request["request_id"]}).mappings().one_or_none()
    if previous:
        if previous["request_hash"]!=req_hash: raise ValueError("Request ID reused with different selection")
        return previous["id"]
    g=request["group_id"]
    group=db.execute(text("""SELECT review_version,review_state FROM ai_incident_groups WHERE id=:g AND workspace_id=:w AND connection_id=:c FOR SHARE"""),
        {"g":g,"w":w,"c":c}).mappings().one_or_none()
    states=("under_review","confirmed","needs_context","reopened")
    if unreviewed_draft:
        # Internal local worker only; never record or imply a human review.
        states+=("candidate","triage")
    if not group or group["review_version"]!=request["expected_version"] or group["review_state"] not in states:
        raise ValueError("Review the current incident before opening a case")
    choices=request["items"]
    if not 1<=len(choices)<=25 or len({x["comment_id"] for x in choices})!=len(choices):
        raise ValueError("Select 1–25 distinct evidence items")
    now=datetime.now(timezone.utc)
    captures=[_capture(db,w,c,g,ch,conn.retention_days,now) for ch in choices]
    case=db.execute(text("""INSERT INTO evidence_cases(workspace_id,connection_id,real_group_id,group_review_version,created_by,title,request_id,request_hash)
        VALUES(:w,:c,:g,:version,:actor,:title,:req,:hash) RETURNING id"""),{"w":w,"c":c,"g":g,"version":group["review_version"],
        "actor":actor,"title":request["title"],"req":request["request_id"],"hash":req_hash}).scalar_one()
    for member,manifest,media,expiry in captures:
        ident=db.execute(text("""INSERT INTO evidence_items(workspace_id,case_id,connection_id,post_id,comment_id,content_version,
            result_id,result_stage,origin_type,source_permalink,text_snapshot,media_id,storage_key,sha256_hex,captured_at,
            retention_until,snapshot_manifest,captured_by)
            VALUES(:w,:case,:c,:post_id,:comment_id,:content_version,:result_id,:stage,'platform_capture',:link,:body,:media,:key,
            :hash,:now,:expiry,CAST(:manifest AS jsonb),:actor) RETURNING id"""),{**member,"w":w,"c":c,"case":case,
            "link":manifest["permalink"],"body":manifest["text"],"media":media["id"] if media else None,
            "key":media["storage_key"] if media else None,"hash":digest(manifest),"now":now,"expiry":expiry,
            "manifest":json.dumps(manifest,ensure_ascii=False),"actor":actor}).scalar_one()
        audit(db,w,actor,"captured",case,item_id=str(ident),manifest_hash=digest(manifest))
    audit(db,w,actor,"case_opened",case,count=len(captures),unreviewed_draft=unreviewed_draft)
    if commit:db.commit()
    return case

def case_row(db,w,c,case):
    return db.execute(text("""SELECT id,title,status,revision,real_group_id,group_review_version,created_at
        FROM evidence_cases WHERE id=:case AND workspace_id=:w AND connection_id=:c"""),
        {"case":case,"w":w,"c":c}).mappings().one_or_none()

def evidence_rows(db,w,c,case,after=None,limit=25):
    rows=db.execute(text("""SELECT e.id,e.sha256_hex,e.snapshot_manifest,
        least(e.retention_until,cv.observed_at+make_interval(days=>coalesce(conn.retention_days,0))) AS retention_until,e.comment_id,e.content_version,
        (sc.current_version=e.content_version AND sc.source_status='available') AS source_current
        FROM evidence_items e JOIN social_comments sc ON sc.id=e.comment_id AND sc.workspace_id=e.workspace_id AND sc.connection_id=e.connection_id
        JOIN comment_versions cv ON cv.comment_id=e.comment_id AND cv.version=e.content_version AND cv.workspace_id=e.workspace_id AND cv.connection_id=e.connection_id AND cv.post_id=e.post_id
        JOIN social_connections conn ON conn.id=e.connection_id AND conn.workspace_id=e.workspace_id
        WHERE e.case_id=:case AND e.workspace_id=:w AND e.connection_id=:c
        AND (CAST(:after AS uuid) IS NULL OR e.id>CAST(:after AS uuid)) ORDER BY e.id LIMIT :limit"""),
        {"case":case,"w":w,"c":c,"after":after,"limit":limit+1}).mappings().all()
    now=datetime.now(timezone.utc);items=[]
    for r in rows[:limit]:
        manifest=r["snapshot_manifest"]
        valid=digest(manifest)==r["sha256_hex"]
        state="expired" if r["retention_until"]<=now else "integrity_failure" if not valid else "available"
        items.append({"id":r["id"],"sha256":r["sha256_hex"],"retention_until":r["retention_until"],
            "status":state,"source_current":r["source_current"],"manifest":manifest if state=="available" else None})
    return items,rows[limit-1]["id"] if len(rows)>limit else None
