"""SS-044 bounded, read-only asset retention review.

Never delete objects based on a single occurrence's expiration. This planner
is not permission to erase bytes: the opt-in cleanup executor rechecks the
same eligibility under the workspace and asset locks.
"""
from sqlalchemy import text

# Count no global totals and do not expose object keys, hashes or source URLs.
# Scope comes only from an authenticated owner connection. Each candidate is
# checked by exact asset ID; shared live references, leases, evidence and
# derivatives prevent recommending deletion.
REVIEW_SQL = """
WITH page AS MATERIALIZED (
    SELECT a.id,a.workspace_id,a.connection_id,a.status,a.created_at,a.file_size_bytes,a.storage_key
    FROM media_assets a
    WHERE a.workspace_id=:w AND a.connection_id=:c
      AND (CAST(:asset AS uuid) IS NULL OR a.id=CAST(:asset AS uuid))
      AND (CAST(:after AS uuid) IS NULL OR a.id>CAST(:after AS uuid))
    ORDER BY a.id LIMIT :limit
)
SELECT p.id,p.status,p.created_at,p.file_size_bytes,
    EXISTS(SELECT 1 FROM comment_media m WHERE m.asset_id=p.id
        AND (m.workspace_id<>p.workspace_id OR m.connection_id<>p.connection_id
            OR m.capture_status IN ('pending','retry','running','legacy')
            OR (m.capture_status='ready' AND (m.retention_until IS NULL OR m.retention_until>now()))
            OR m.retention_until>now())) AS protected_occurrence,
    EXISTS(SELECT 1 FROM media_derivatives d WHERE d.asset_id=p.id)
      OR EXISTS(SELECT 1 FROM evidence_items e WHERE e.workspace_id=p.workspace_id AND
          (e.storage_key=p.storage_key OR EXISTS(SELECT 1 FROM comment_media m WHERE m.asset_id=p.id
            AND (e.media_id=m.id OR e.comment_id=m.comment_id))))
      OR EXISTS(SELECT 1 FROM report_versions r WHERE r.workspace_id=p.workspace_id AND r.document_storage_key=p.storage_key)
      OR EXISTS(SELECT 1 FROM ai_model_runs r JOIN comment_media m ON m.comment_id=r.comment_id AND m.workspace_id=r.workspace_id
          WHERE m.asset_id=p.id)
      OR EXISTS(SELECT 1 FROM scan_findings f JOIN comment_media m ON m.comment_id=f.comment_id AND m.workspace_id=f.workspace_id
          WHERE m.asset_id=p.id)
      OR EXISTS(SELECT 1 FROM moderation_actions f JOIN comment_media m ON m.comment_id=f.comment_id AND m.workspace_id=f.workspace_id
          WHERE m.asset_id=p.id)
      OR EXISTS(SELECT 1 FROM analysis_batch_members b JOIN comment_media m
          ON m.comment_id=b.comment_id AND m.content_version=b.content_version
          WHERE m.asset_id=p.id) AS dependent_data,
    (CAST(:days AS integer) IS NOT NULL
      AND p.created_at<=now()-make_interval(days=>CAST(:days AS integer))) AS old_enough
FROM page p ORDER BY p.id
"""


def reason(row,retention_days):
    return ("policy_not_set" if not retention_days else
            "live_or_inflight_reference" if row["protected_occurrence"] else
            "dependent_data" if row["dependent_data"] else
            "retention_not_elapsed" if not row["old_enough"] else
            "operator_review")


def review_asset(db,workspace,connection,retention_days,asset_id):
    row=db.execute(text(REVIEW_SQL),{"w":workspace,"c":connection,"days":retention_days,
        "after":None,"asset":asset_id,"limit":1}).mappings().one_or_none()
    return None if row is None else reason(row,retention_days)


def review_assets(db,workspace,connection,retention_days,*,after=None,limit=25):
    if not 1<=limit<=100:
        raise ValueError("Invalid review page size")
    rows=db.execute(text(REVIEW_SQL),{"w":workspace,"c":connection,"days":retention_days,
        "after":after,"asset":None,"limit":limit+1}).mappings().all()
    more=len(rows)>limit
    result=[]
    for row in rows[:limit]:
        result.append({"id":str(row["id"]),"status":row["status"],"created_at":row["created_at"],
                       "file_size_bytes":row["file_size_bytes"],"review_reason":reason(row,retention_days)})
    return {"assets":result,"next_after_id":result[-1]["id"] if more else None,
            "has_more":more,"automatic_purge":False,"deletion_performed":False}
