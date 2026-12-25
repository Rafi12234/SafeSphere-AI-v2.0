"""SS-041: validate a release evidence bundle; never deploy or grant approval.

The operator must independently authenticate evidence and reviewer authority.
The result is a mechanical consistency check, not a release decision.
"""
import argparse,hashlib,json,re
from datetime import datetime,timezone,timedelta
from pathlib import Path
from sqlalchemy import text

PRIVATE=("exact_commit_ci","schema_and_backup","private_object_restore","authorized_page_live",
    "paid_model_eval","legal_rag_review","manual_ui_acceptance","retention_and_privacy",
    "billing_reconciliation","worker_alerts","scale_acceptance","telegram_live")
PUBLIC=PRIVATE+("meta_app_review","unrelated_authorized_page","provider_data_terms","tax_payment_review",
    "public_security_review","public_legal_terms","operations_slo")
HASH=re.compile(r"^[0-9a-f]{64}$")
COMMIT=re.compile(r"^[0-9a-f]{40}$")
from .database_preflight import EXPECTED_HEAD as EXPECTED_SCHEMA
MAX_ARTIFACT=32*1024*1024
def required(channel):
    if channel=="private":return PRIVATE
    if channel=="public":return PUBLIC
    raise ValueError("Unknown release channel")
def file_hash(root,name):
    if not isinstance(name,str) or len(name)>240 or not name:return None
    p=Path(name)
    if p.is_absolute() or ".." in p.parts:return None
    root=root.resolve()
    try:
        path=(root/p).resolve(strict=True)
        if not path.is_relative_to(root) or not path.is_file() or path.stat().st_size>MAX_ARTIFACT:return None
        h=hashlib.sha256()
        with path.open("rb") as f:
            while chunk:=f.read(65536):h.update(chunk)
        return h.hexdigest()
    except (OSError,ValueError):return None
def validate(manifest,root,channel,commit,*,now=None):
    now=now or datetime.now(timezone.utc);gates=required(channel);issues=[]
    if not isinstance(commit,str) or not COMMIT.fullmatch(commit):raise ValueError("Exact 40-character commit required")
    if not isinstance(manifest,dict) or manifest.get("schema")!="ss-release-evidence-v1" or manifest.get("channel")!=channel or manifest.get("commit")!=commit:
        issues.append("manifest_scope_mismatch")
    items=manifest.get("gates",{}) if isinstance(manifest,dict) else {}
    if not isinstance(items,dict):items={}
    for gate in gates:
        item=items.get(gate)
        if not isinstance(item,dict) or item.get("status")!="reviewed_pass":
            issues.append(gate+":missing_review");continue
        reviewer=item.get("reviewer_role")
        if not isinstance(reviewer,str) or not reviewer.strip() or len(reviewer)>120:
            issues.append(gate+":missing_reviewer")
        try:
            stamp=datetime.fromisoformat(item["reviewed_at"].replace("Z","+00:00"))
            if stamp.tzinfo is None or not now-timedelta(days=30)<=stamp<=now:raise ValueError
        except (ValueError,TypeError,KeyError,AttributeError):issues.append(gate+":invalid_review_date")
        if item.get("commit")!=commit:issues.append(gate+":stale_commit")
        digest=item.get("sha256")
        if not isinstance(digest,str) or not HASH.fullmatch(digest) or file_hash(root,item.get("artifact"))!=digest:
            issues.append(gate+":artifact_mismatch")
    return {"channel":channel,"commit":commit,"required_gates":len(gates),"issues":issues,
        "bundle_consistent":not issues,"release_authorized":False,"limitation":"Reviewer assertions and external evidence require independent human verification."}
def environment(db,s,channel):
    issues=[]
    current=db.execute(text("SELECT version_num FROM alembic_version")).scalars().all()
    if current!=[EXPECTED_SCHEMA]:issues.append("schema_head_mismatch")
    if s.facebook_mock:issues.append("fictional_mode_enabled")
    if not s.cookie_secure or not s.app_origin.startswith("https://"):issues.append("secure_https_cookie_required")
    for flag in ("comment_ingestion_enabled","meta_gateway_enabled","media_storage_enabled","ai_real_runs_enabled",
        "ai_real_scheduler_enabled","ai_public_launch_enabled","ai_a1_enabled","ai_a2_enabled","ai_incidents_enabled",
        "ai_evidence_enabled","ai_policy_enabled","ai_reports_enabled","ai_mcp_enabled","ai_copilot_enabled",
        "ai_revisions_enabled","ai_delivery_enabled","billing_enabled","ops_enabled","security_hardening_enabled","telegram_enabled"):
        if not getattr(s,flag):issues.append("disabled:"+flag)
    from .media_storage import storage_configured,provider
    from .telegram import configured as telegram_configured
    from .real_run import configured as real_configured
    from .analysis_api import default_models
    if not storage_configured(s) or (provider(s)=='s3' and s.media_s3_allow_local_http):issues.append("private_storage_configuration_missing")
    if not telegram_configured(s):issues.append("telegram_configuration_missing")
    if not real_configured(s) or not default_models(s):issues.append("real_model_configuration_missing")
    if len(s.ops_metrics_token)<32:issues.append("operator_metrics_token_missing")
    if channel=="public":
        # Nothing in current code can certify payment/tax or Meta public approval.
        issues.append("public_release_requires_separate_operator_deployment_authorization")
    return {"schema":current,"configuration_issues":issues,"release_authorized":False}
def main():
    from .config import get_settings
    from .db import get_engine
    from sqlalchemy.orm import Session
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("--channel",choices=("private","public"),required=True)
    p.add_argument("--commit",required=True);p.add_argument("--manifest",type=Path,required=True);p.add_argument("--artifact-root",type=Path,required=True)
    p.add_argument("--check-env",action="store_true");args=p.parse_args()
    if args.manifest.stat().st_size>1_000_000:raise SystemExit("Manifest exceeds bound")
    result=validate(json.loads(args.manifest.read_text(encoding="utf-8")),args.artifact_root,args.channel,args.commit)
    if args.check_env:
        with Session(get_engine()) as db:
            db.execute(text("SET TRANSACTION READ ONLY"))
            result.update(environment(db,get_settings(),args.channel))
    print(json.dumps(result,indent=2))
    raise SystemExit(1 if result["issues"] or result.get("configuration_issues") else 0)
if __name__=="__main__":main()
