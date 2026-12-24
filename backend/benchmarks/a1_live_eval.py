"""Explicitly budgeted synthetic-only A1 provider evaluation.

Default is a no-network plan. No production data, DB writes, run creation or
model promotion. --execute requires an environment key, a reviewed current
price snapshot and a finite direct-cost cap. No retries or resume after
ambiguous submission: the durable journal is the reconciliation artifact.
"""
import argparse
from datetime import date,datetime,timezone
from decimal import Decimal,localcontext
import json
import os
from pathlib import Path
import re
from types import SimpleNamespace
from uuid import uuid4,UUID
from app.a1_provider import (ApprovedConfig,PROMPT_KEY,POLICY_KEY,EXTRACTOR_KEY,
    key_configured,request_body,send_request,decode_usage,decode_output)
from app.ai_costs import amount,quantities,calculate,canonical
from app.ai_text import build_input
from .a1_evaluation import corpus_hash,evaluate,validate_corpus
from .a1_seed_corpus import corpus

ADAPTER_VERSION="ss016-responses-online-v1"

def reviewed_config(document):
    required={"model_id","revision","price_source","price_verified_on","rates",
              "max_input_tokens","max_output_tokens","max_direct_usd"}
    if not isinstance(document,dict) or set(document)!=required:
        raise ValueError("Complete evaluation configuration required")
    for name in ("model_id","revision"):
        value=document[name]
        if not isinstance(value,str) or not re.fullmatch(r"[A-Za-z0-9._:-]{1,200}",value) or value.upper().startswith(("YOUR","REPLACE","PLACEHOLDER")):
            raise ValueError("Explicit reviewed model ID and revision required")
    source=document["price_source"]
    if not isinstance(source,str) or not source.startswith("https://") or len(source)>512:
        raise ValueError("Verified HTTPS price source required")
    verified=date.fromisoformat(document["price_verified_on"])
    if not 0<=(datetime.now(timezone.utc).date()-verified).days<=30:
        raise ValueError("Price must be reviewed within the last 30 days")
    rates=quantities(document["rates"])
    if set(rates)!={"input_tokens","cached_input_tokens","output_tokens"} or rates["cached_input_tokens"]>rates["input_tokens"]:
        raise ValueError("Non-overlapping standard token rates required")
    if not rates["input_tokens"] or not rates["output_tokens"]:
        raise ValueError("Explicit positive paid model rates required")
    inp,out=document["max_input_tokens"],document["max_output_tokens"]
    if type(inp) is not int or type(out) is not int or not 4096<=inp<=131072 or not 256<=out<=4096:
        raise ValueError("Reviewed token bounds required")
    cap=amount(document["max_direct_usd"])
    if not 0<cap<=Decimal("100"):
        raise ValueError("Evaluation direct spend cap must be positive and <= 100 USD")
    approval=ApprovedConfig(document["model_id"],None,inp,out,None,None)
    max_units={"input_tokens":inp,"cached_input_tokens":0,"output_tokens":out}
    worst,_,_=calculate(canonical(rates),max_units,False)
    return approval,canonical(rates),cap,worst

def _sum(a,b):
    with localcontext() as ctx:
        ctx.prec=80
        return a+b

def groups(rows,split,approval,batch_size):
    """Build actual compatible microbatch bodies; preserve all selected IDs."""
    from app.a1_microbatch import eligible,body_for,BatchApproval
    if type(batch_size) is not int or not 1<=batch_size<=25:
        raise ValueError("Invalid batch size")
    pending={}
    singles=[]
    for row in rows:
        if row["split"]!=split: continue
        ident=SimpleNamespace(comment_id=UUID(row["id"]),content_version=1)
        prepared=build_input(row["text"],row.get("caption"),parent_expected="missing_context" in row["tags"])
        pair=(ident,prepared)
        if batch_size==1 or not eligible(prepared): singles.append([pair])
        else: pending.setdefault(prepared.context_hash,[]).append(pair)
    batches=singles+[items[i:i+batch_size] for items in pending.values() for i in range(0,len(items),batch_size)]
    approved=BatchApproval(None,batch_size,approval.max_input_tokens,approval.max_output_tokens)
    for items in batches:
        if len(items)>1:
            try:
                body=body_for(items,approval,approved)
            except ValueError:
                # No silent omission when the configured token bound is small.
                for ident,prepared in items: yield [(ident,prepared)],request_body(ident,prepared,approval)
            else: yield items,body
        else:
            ident,prepared=items[0];yield items,request_body(ident,prepared,approval)

def plan(document,rows,split,batch_size=1):
    validate_corpus(rows)
    if split not in ("dev","test"):
        raise ValueError("Invalid split")
    approval,rates,cap,worst=reviewed_config(document)
    requests=list(groups(rows,split,approval,batch_size))
    count=sum(len(items) for items,_ in requests)
    if not count: raise ValueError("Empty split")
    with localcontext() as ctx:
        ctx.prec=80
        maximum=worst*len(requests)
    return {"model_id":approval.model_id,"split":split,"count":count,"request_count":len(requests),
        "requested_batch_size":batch_size,"actual_batch_sizes":[len(items) for items,_ in requests],
        "corpus_hash":corpus_hash(rows),"max_direct_usd_per_request":str(worst),
        "maximum_direct_usd":str(maximum),"approved_cap_usd":str(cap),"all_items_within_cap":maximum<=cap,
        "network_used":False,"promotion_eligible":False}

def _append(file,record):
    file.write(json.dumps(record,ensure_ascii=False,allow_nan=False,separators=(",",":"))+"\n")
    file.flush()
    os.fsync(file.fileno())

def _write_new(path,data):
    with path.open("x",encoding="utf-8") as file:
        file.write(json.dumps(data,ensure_ascii=False,indent=2,allow_nan=False)+"\n")
        file.flush();os.fsync(file.fileno())

def execute(document,settings,directory,*,split="dev",client_factory=None,review_bundle=None,batch_size=1):
    # Corpus is the fixed authored seed only. Never read arbitrary comment
    # files, provider data, or a database in this paid diagnostic.
    from .reviewed_evaluation import load_bundle
    rows=corpus() if review_bundle is None else load_bundle(review_bundle)
    preview=plan(document,rows,split,batch_size)
    approval,rates,cap,worst=reviewed_config(document)
    if not key_configured(settings):
        raise ValueError("Server-side OpenAI API key is missing or invalid")
    if not preview["all_items_within_cap"]:
        raise ValueError("Worst-case cost for the complete split exceeds explicit cap")
    directory=Path(directory)
    # Never resume or overwrite a run, including an interrupted one.
    directory.mkdir(mode=0o700,parents=False,exist_ok=False)
    _write_new(directory/"plan.json",{"plan":preview,"reviewed_configuration":document,
        "prompt_key":PROMPT_KEY,"policy_key":POLICY_KEY,"extractor_key":EXTRACTOR_KEY})
    predictions=[]
    spent=Decimal(0)
    status="completed"
    ambiguous_reserved=Decimal(0)
    seen=set()
    with (directory/"journal.jsonl").open("x",encoding="utf-8") as journal:
        for items,body in groups(rows,split,approval,batch_size):
            if _sum(spent,worst)>cap:
                status="budget_blocked"
                break
            ids=[str(i.comment_id) for i,_ in items]
            call=uuid4()
            _append(journal,{"event":"dispatch","call":str(call),"ids":ids,"reserved_direct_usd":str(worst)})
            try:
                import time
                started=time.monotonic()
                response=send_request(settings,body,call,client_factory=client_factory)
                latency=(time.monotonic()-started)*1000
                request_id,units=decode_usage(response,approval)
                if request_id in seen:
                    raise ValueError("Duplicate provider request")
                seen.add(request_id)
                direct,_,_=calculate(rates,units,False)
            except Exception:
                ambiguous_reserved=worst
                status="ambiguous"
                _append(journal,{"event":"ambiguous","call":str(call),"ids":ids,"reserved_direct_usd":str(worst)})
                break
            spent=_sum(spent,direct)
            _append(journal,{"event":"usage","call":str(call),"ids":ids,
                "provider_request_id":request_id,"units":units,"direct_usd":str(direct)})
            try:
                if len(items)==1:
                    ident,prepared=items[0]
                    outputs={ids[0]:decode_output(response,ident,prepared)}
                else:
                    from app.a1_microbatch import outputs_for
                    outputs=outputs_for(response,items)
            except (ValueError,TypeError,KeyError,AttributeError):
                outputs={}
            for ident in ids:
                if ident not in outputs:
                    _append(journal,{"event":"invalid_output","call":str(call),"id":ident})
                else:
                    item={"id":ident,"output":outputs[ident],"latency_ms":latency}
                    _append(journal,{"event":"prediction","call":str(call),"prediction":item})
                    predictions.append(item)
            if spent>cap or direct>worst:
                status="usage_exceeded_estimate"
                break
    document_out={"corpus_hash":preview["corpus_hash"],"provenance":{
        "kind":"approved_provider_eval","candidate":approval.model_id,"revision":document["revision"],
        "prompt_key":PROMPT_KEY,"policy_key":POLICY_KEY,"adapter_version":ADAPTER_VERSION+f"-batch-{batch_size}"},
        "predictions":predictions}
    report=evaluate(rows,document_out,split=split)
    report["execution"]={"status":status,"direct_usd":str(spent),
        "ambiguous_reserved_direct_usd":str(ambiguous_reserved),"cap_usd":str(cap),
        "journal":"journal.jsonl","request_count":len(seen),"requested_batch_size":batch_size}
    _write_new(directory/"predictions.json",document_out)
    _write_new(directory/"report.json",report)
    return report

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config",type=Path,required=True)
    parser.add_argument("--split",choices=("dev","test"),default="dev")
    parser.add_argument("--execute",action="store_true",help="Explicitly authorize paid synthetic evaluation")
    parser.add_argument("--run-name",help="New unique run name under ignored eval_runs/")
    parser.add_argument("--review-bundle",type=Path)
    parser.add_argument("--batch-size",type=int,default=1)
    args=parser.parse_args()
    try:
        document=json.loads(args.config.read_text(encoding="utf-8"))
        from .reviewed_evaluation import load_bundle
        bundle=json.loads(args.review_bundle.read_text(encoding="utf-8")) if args.review_bundle else None
        preview=plan(document,corpus() if bundle is None else load_bundle(bundle),args.split,args.batch_size)
        if not args.execute:
            print(json.dumps(preview,indent=2));return
        if not args.run_name or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}",args.run_name):
            raise ValueError("Unique --run-name required")
        from app.config import get_settings
        root=Path(__file__).resolve().parent.parent/"eval_runs"
        root.mkdir(mode=0o700,exist_ok=True)
        if root.is_symlink():
            raise ValueError("Invalid run directory")
        result=execute(document,get_settings(),root/args.run_name,split=args.split,review_bundle=bundle,batch_size=args.batch_size)
        print(json.dumps(result["execution"],indent=2))
        if result["execution"]["status"]!="completed":
            raise SystemExit(2)
    except (ValueError,OSError,RuntimeError):
        raise SystemExit("Evaluation configuration/run unavailable. Verify reviewed config, key, cap and new run name; inspect any existing journal.") from None

if __name__=="__main__":
    main()
