"""Deletion review inventory. Never claim removal of legal/financial evidence."""
from sqlalchemy import text
# Fixed internal identifiers; no user-controlled SQL fragments.
TABLES={
 "analysis_runs":"analysis_runs","incident_groups":"ai_incident_groups","evidence_cases":"evidence_cases",
 "private_media":"media_assets","report_jobs":"a4_report_jobs","reports":"report_versions","copilot_turns":"a5_turns",
 "revision_threads":"report_revision_threads","delivery_packages":"report_delivery_packages","telegram_feedback":"telegram_feedback",
 "provider_cost_reservations":"ai_cost_reservations",
}
def inventory(db,w,c):
    p={"w":w,"c":c}
    results={}
    for category,table in TABLES.items():
        results[category]=db.execute(text(f"""SELECT EXISTS(SELECT 1 FROM {table} WHERE workspace_id=:w AND connection_id=:c)"""),p).scalar_one()
    return {"dependency_present":results,"operator_review_required":any(results.values()),"provider_erasure_verified":False,"backup_erasure_verified":False,
        "policy":"Evidence, private objects, provider usage, and financial records require reviewed disposition. No automatic deletion claim."}
