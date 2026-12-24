"""Synthetic-only Gemini A1/A2/A4/A5 smoke. No Facebook or database access.

Run python -m benchmarks.gemini_demo --stage text (offline plan).
Explicit --execute enables one authored sample; no arbitrary user input.
"""
import argparse,json
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4
from app import a1_provider as a1,a2_provider as a2,a4_provider as a4,a5_provider as a5,gemini_demo_transport as g
from app.provider_projection import project
from app.ai_text import build_input,TextStageOutput,validate_against_input
from app.ai_media_contract import MediaStageOutput,validate_media_output
from .a2_live_eval import prepare

STAGES=("text","image","gif","video","report","copilot")
def fixture(stage,model):
    approval=SimpleNamespace(model_id=model,max_input_tokens=32768,max_output_tokens=2048,max_image_tokens_per_frame=1024)
    if stage=="text":
        ident=SimpleNamespace(comment_id=uuid4(),content_version=1)
        inp=build_input("ধন্যবাদ, চমৎকার কাজ!", "Synthetic demonstration")
        def validate(value):
            parsed=TextStageOutput.model_validate(value)
            if parsed.comment_id!=str(ident.comment_id) or parsed.content_version!=1:raise ValueError("Invalid text identity")
            return validate_against_input(parsed,inp).model_dump(mode="json")
        return a1.request_body(ident,inp,approval),validate,34816
    if stage in ("image","gif","video"):
        ident,inp,_=next(x for x in prepare() if x[0].stage==stage)
        def validate(value):
            parsed=MediaStageOutput.model_validate(value)
            if parsed.comment_id!=str(ident.comment_id) or parsed.content_version!=1:raise ValueError("Invalid media identity")
            return validate_media_output(parsed,inp).model_dump(mode="json")
        return a2.request_body(ident,inp,approval),validate,34816
    a={"model_id":model,"max_input_tokens":32768,"max_output_tokens":2048}
    if stage=="report":
        manifest={"evidence":[{"id":str(uuid4()),"source_current":True,"manifest":{"text":"Synthetic comment for report review",
          "post_caption":"Synthetic post","assessment":{"payload":{"primary_label":"safe","severity":"none","coverage":"complete"}}}}],"citations":[]}
        return a4.body_for(manifest,a),lambda v:a4.validate(v,manifest),34816
    if stage=="copilot":
        cards=[{"label":"synthetic evidence","coverage":"partial","requires_review":True}]
        return a5.body_for("What requires human review?",cards,a),lambda v:a5.validate(v,len(cards)),34816
    raise ValueError("Unknown demo stage")
def execute(stage,s,*,confirmed=False,client_factory=None,journal_path=None):
    if getattr(s,"safesphere_profile","advanced")=="hackathon":
        if not confirmed:raise g.Blocked("Confirm one unbilled project first")
        s=s.model_copy(update={"gemini_free_project_confirmed":True})
    if not g.configured(s):raise g.Blocked("Configure and confirm a single unpaid Gemini project first")
    body,validate,bound=fixture(stage,s.gemini_model)
    restore=lambda value:value
    if stage in ("text","image","gif","video"):body,restore=project(body)
    guard=g.Guard(journal_path or Path(__file__).resolve().parents[1]/"eval_runs"/"gemini-demo-quota.sqlite3",s)
    versions=[]
    ident,usage,value=g.dispatch(s,guard,body,bound,client_factory=client_factory,version_observer=versions.append)
    result=validate(restore(value)) if value is not None else None
    return {"stage":stage,"synthetic_only":True,"response_id":ident,"model_version":versions[0],
        "usage":usage,"result":result,"outcome":"validated" if result is not None else "no_result_review_required",
        "real_pipeline_enabled":False,"cost_status":"unpaid_project_operator_confirmed_not_invoice_verified"}

def main():
    from app.config import get_settings
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("--stage",choices=STAGES,required=True)
    p.add_argument("--execute",action="store_true");p.add_argument("--confirm-free-project",action="store_true")
    args=p.parse_args();s=get_settings()
    if not args.execute:
        print(json.dumps({"stage":args.stage,"synthetic_only":True,"network_used":False,
            "configured":bool(s.gemini_demo_enabled and s.gemini_api_key) if s.safesphere_profile=="hackathon" else g.configured(s),
            "real_pipeline_enabled":False}))
        return
    try:result=execute(args.stage,s,confirmed=args.confirm_free_project)
    except g.Blocked as exc:raise SystemExit(str(exc)) from None
    except (ValueError,TypeError,OSError):raise SystemExit("Synthetic response or fixture failed validation; no automatic retry") from None
    print(json.dumps(result,ensure_ascii=False))
    if result["result"] is None:raise SystemExit(2)
if __name__=="__main__":main()
