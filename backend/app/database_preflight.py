"""Read-only operator preflight. No migration, credential disclosure or provider call."""
import json
from sqlalchemy import text
EXPECTED_HEAD="0040_gemini_project_scheduler"
REQUIRED=set("gemini_free_run_inputs gemini_free_run_consents ai_model_runs alembic_version analysis_batch_members analysis_batch_stages analysis_batches analysis_run_current analysis_run_statistics analysis_runs analysis_stage_receipts audit_logs auth_sessions comment_ingestion_jobs comment_media comment_versions data_deletion_requests evidence_cases evidence_items incident_findings incidents media_assets media_derivatives meta_rate_buckets moderation_actions notification_events oauth_states outbox_events post_statistics post_sync_schedules post_sync_state post_webhook_subscriptions processing_tasks report_versions scan_findings scan_posts scans social_authors social_comments social_connections social_posts usage_ledger users webhook_events workspace_memberships workspaces model_registry analysis_run_models ai_stage_results ai_stage_result_links ai_price_catalog ai_workspace_budgets ai_run_budgets ai_cost_reservations gemini_project_quota ai_cost_events ai_a1_model_approvals ai_text_transfer_approvals ai_a2_model_approvals ai_media_transfer_approvals ai_incident_groups ai_incident_members ai_incident_queue ai_incident_reviews ai_a1_microbatch_approvals ai_microbatch_calls ai_microbatch_items ai_a1_async_batch_approvals ai_async_batches ai_async_batch_items ai_a1_escalation_approvals analysis_run_text_escalation ai_text_escalation_receipts policy_sources policy_source_versions policy_review_events policy_indexes policy_chunks ai_report_approvals ai_report_transfer_approvals a4_report_jobs ai_report_cost_events ai_copilot_approvals ai_copilot_transfer_approvals a5_turns ai_copilot_cost_events telegram_pairings telegram_links telegram_inbox telegram_feedback telegram_outbox report_revision_threads report_revision_messages report_delivery_packages report_package_approvals report_package_receipts billing_cap_changes billing_statement_reviews billing_adjustments billing_provider_receipts ops_worker_heartbeats ops_health_samples auth_attempt_buckets".split())
VIEWS={"billing_actual_events","billing_held_reservations"}
CHECKS={
 "author_scope_mismatch":"""SELECT count(*) FROM social_comments c JOIN social_authors a ON a.id=c.author_id
 WHERE (c.workspace_id,c.connection_id,c.is_demo) IS DISTINCT FROM (a.workspace_id,a.connection_id,a.is_demo)""",
 "post_scope_mismatch":"""SELECT count(*) FROM social_comments c JOIN social_posts p ON p.id=c.post_id
 WHERE (c.workspace_id,c.connection_id) IS DISTINCT FROM (p.workspace_id,p.connection_id)""",
 "missing_current_version":"""SELECT count(*) FROM social_comments c LEFT JOIN comment_versions v ON v.comment_id=c.id AND v.version=c.current_version
 AND v.workspace_id=c.workspace_id AND v.connection_id=c.connection_id AND v.post_id=c.post_id
 WHERE NOT c.is_demo AND v.comment_id IS NULL""",
 "media_scope_mismatch":"""SELECT count(*) FROM comment_media m JOIN social_comments c ON c.id=m.comment_id
 WHERE NOT m.is_demo AND (m.workspace_id,m.connection_id,m.post_id) IS DISTINCT FROM (c.workspace_id,c.connection_id,c.post_id)""",
 "asset_scope_mismatch":"""SELECT count(*) FROM comment_media m JOIN media_assets a ON a.id=m.asset_id
 WHERE (m.workspace_id,m.connection_id) IS DISTINCT FROM (a.workspace_id,a.connection_id)""",
}
def scope_counts(db,workspace=None):
    # The operator preflight always uses the global default. Scoped evaluation
    # is available for isolated CI fixtures, not for declaring global readiness.
    result={}
    for name,sql in CHECKS.items():
        if workspace is None:
            result[name]=db.execute(text(sql)).scalar_one()
        else:
            alias="m" if name in ("media_scope_mismatch","asset_scope_mismatch") else "c"
            result[name]=db.execute(text(sql+" AND "+alias+".workspace_id=:workspace"),{"workspace":workspace}).scalar_one()
    return result

def inspect(db):
    db.execute(text("SET TRANSACTION READ ONLY"))
    db.execute(text("SET LOCAL statement_timeout='10000ms'"))
    tables=set(db.execute(text("SELECT table_name FROM information_schema.tables WHERE table_schema='public' AND table_type='BASE TABLE'")).scalars())
    views=set(db.execute(text("SELECT table_name FROM information_schema.views WHERE table_schema='public'")).scalars())
    revisions=db.execute(text("SELECT version_num FROM alembic_version")).scalars().all() if "alembic_version" in tables else []
    fk=db.execute(text("SELECT count(*),count(*) FILTER(WHERE NOT convalidated) FROM pg_constraint WHERE contype='f' AND connamespace='public'::regnamespace")).one()
    indexes=db.execute(text("""SELECT count(*),count(*) FILTER(WHERE NOT indisvalid OR NOT indisready)
        FROM pg_index i JOIN pg_class c ON c.oid=i.indrelid WHERE c.relnamespace='public'::regnamespace""")).one()
    unvalidated=db.execute(text("SELECT count(*) FROM pg_constraint WHERE NOT convalidated AND connamespace='public'::regnamespace")).scalar_one()
    missing=sorted(REQUIRED-tables);missing_views=sorted(VIEWS-views)
    result={"schema_revision":revisions,"expected_revision":EXPECTED_HEAD,"table_count":len(tables),"missing_tables":missing,"missing_views":missing_views,
        "foreign_keys":fk[0],"unvalidated_foreign_keys":fk[1],"unvalidated_constraints":unvalidated,"indexes":indexes[0],"invalid_indexes":indexes[1],
        "vector_available":"policy_chunk_vectors" in tables,"scope_checks":{},"activation":{}}
    core={"social_comments","social_authors","social_posts","comment_versions","comment_media","media_assets","social_connections"}
    if core<=tables:
        result["scope_checks"]=scope_counts(db)
        result["activation"]={
            "real_comments":db.execute(text("SELECT count(*) FROM social_comments WHERE NOT is_demo")).scalar_one(),
            "real_comments_without_author":db.execute(text("SELECT count(*) FROM social_comments WHERE NOT is_demo AND author_id IS NULL")).scalar_one(),
            "connected_pages_with_token":db.execute(text("SELECT count(*) FROM social_connections WHERE NOT is_demo AND status='connected' AND encrypted_token IS NOT NULL")).scalar_one(),
            "connected_pages_without_retention":db.execute(text("SELECT count(*) FROM social_connections WHERE NOT is_demo AND status='connected' AND retention_days IS NULL")).scalar_one(),
            "media_capture_pending":db.execute(text("SELECT count(*) FROM comment_media WHERE NOT is_demo AND capture_status IN ('pending','retry','running')")).scalar_one()}
    result["schema_and_checked_links_ready"]=bool(revisions==[EXPECTED_HEAD] and not missing and not missing_views and not unvalidated and not indexes[1]
        and result["scope_checks"] and not any(result["scope_checks"].values()))
    result["live_provider_or_storage_verified"]=False
    return result
def main():
    from .db import get_engine
    try:
        with get_engine().connect() as db:report=inspect(db)
    except Exception:raise SystemExit("Preflight unavailable; inspect authorized database connectivity/schema. No data changed.") from None
    print(json.dumps(report,indent=2))
    raise SystemExit(0 if report["schema_and_checked_links_ready"] else 1)
if __name__=="__main__":main()
