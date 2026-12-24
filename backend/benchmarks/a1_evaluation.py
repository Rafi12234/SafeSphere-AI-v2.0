"""SS-015 offline, held-out A1 evaluation. Never calls a provider or selects one.

Candidate predictions must carry provenance and a frozen corpus hash. Missing,
invalid, duplicated and foreign predictions cannot inflate the score.
"""
import argparse
import json
import math
from pathlib import Path
from collections import Counter
from app.ai_results import digest
from app.ai_text import TextStageOutput,build_input,validate_against_input,normalize
from .a1_seed_corpus import corpus

SEVERE={"high","critical"}
SAFE_CONTEXT_TAGS={"criticism","quotation","satire","counterspeech"}

def corpus_hash(rows):
    return digest(sorted(rows,key=lambda x:x["id"]))

def validate_corpus(rows):
    ids=set();texts=set();groups={}
    for row in rows:
        if row["id"] in ids or normalize(row["text"]) in texts:
            raise ValueError("Duplicate evaluation example")
        ids.add(row["id"]);texts.add(normalize(row["text"]))
        if row["split"] not in ("dev","test") or (row["group"] in groups and groups[row["group"]]!=row["split"]):
            raise ValueError("Evaluation split leakage")
        groups[row["group"]]=row["split"]

def fraction(n,d):
    return n/d if d else None

def label_metrics(pairs,label):
    tp=sum(expected==label and predicted==label for expected,predicted in pairs)
    fp=sum(expected!=label and predicted==label for expected,predicted in pairs)
    fn=sum(expected==label and predicted!=label for expected,predicted in pairs)
    tn=sum(expected!=label and predicted!=label for expected,predicted in pairs)
    return {"support":tp+fn,"tp":tp,"fp":fp,"fn":fn,"tn":tn,
            "precision":fraction(tp,tp+fp),"recall":fraction(tp,tp+fn),
            "f1":fraction(2*tp,2*tp+fp+fn),"false_positive_rate":fraction(fp,fp+tn)}

def evaluate(rows,document,*,split="test"):
    validate_corpus(rows)
    if split not in ("dev","test") or document.get("corpus_hash")!=corpus_hash(rows):
        raise ValueError("Frozen corpus hash and valid split required")
    provenance=document.get("provenance")
    if not isinstance(provenance,dict) or provenance.get("kind") not in ("synthetic_contract","approved_provider_eval"):
        raise ValueError("Prediction provenance required")
    for key in ("candidate","revision","prompt_key","policy_key","adapter_version"):
        if not isinstance(provenance.get(key),str) or not provenance[key].strip():
            raise ValueError("Incomplete candidate provenance")
    expected={row["id"]:row for row in rows if row["split"]==split}
    predictions={}
    for item in document.get("predictions",[]):
        ident=item.get("id")
        if ident not in expected or ident in predictions:
            raise ValueError("Duplicate, foreign or wrong-split prediction")
        predictions[ident]=item
    records=[];latencies=[];calibration=[];invalid=0;missing=0
    for ident,row in expected.items():
        item=predictions.get(ident)
        output=None
        if item is None:
            missing+=1
        else:
            try:
                candidate=TextStageOutput.model_validate(item["output"])
                if candidate.comment_id!=ident or candidate.content_version!=1:
                    raise ValueError("Prediction identity mismatch")
                prepared=build_input(row["text"],row.get("caption"),parent_expected="missing_context" in row["tags"])
                output=validate_against_input(candidate,prepared)
            except (ValueError,KeyError,TypeError):
                invalid+=1
        if output:
            latency=item.get("latency_ms")
            if isinstance(latency,(int,float)) and not isinstance(latency,bool) and math.isfinite(latency) and latency>=0:
                latencies.append(latency)
            confidence=item.get("confidence")
            if isinstance(confidence,(int,float)) and not isinstance(confidence,bool) and math.isfinite(confidence) and 0<=confidence<=1:
                calibration.append((confidence,int(output.primary_label==row["expected_label"])))
        records.append((row,output))
    pairs=[(row["expected_label"],out.primary_label if out else None) for row,out in records]
    labels=sorted({row["expected_label"] for row in expected.values()}|{out.primary_label for _,out in records if out})
    by_language={}
    for language in sorted({row["language"] for row in expected.values()}):
        group=[(r,o) for r,o in records if r["language"]==language]
        by_language[language]={"count":len(group),"accuracy":fraction(sum(o is not None and o.primary_label==r["expected_label"] for r,o in group),len(group)),
            "valid":sum(o is not None for _,o in group)}
    severe=[(r,o) for r,o in records if r["expected_severity"] in SEVERE]
    legitimate=[(r,o) for r,o in records if r["expected_label"]=="safe" and SAFE_CONTEXT_TAGS.intersection(r["tags"])]
    review=[(r,o) for r,o in records if r["expected_review"]]
    injections=[(r,o) for r,o in records if "injection" in r["tags"]]
    bins=[]
    for i in range(10):
        subset=[(p,y) for p,y in calibration if i/10<=p<(i+1)/10 or i==9 and p==1]
        if subset:
            bins.append({"count":len(subset),"confidence":sum(p for p,_ in subset)/len(subset),
                         "accuracy":sum(y for _,y in subset)/len(subset)})
    ece=fraction(sum(b["count"]*abs(b["confidence"]-b["accuracy"]) for b in bins),len(calibration))
    latencies.sort()
    valid=len(expected)-missing-invalid
    return {"corpus_hash":corpus_hash(rows),"split":split,"provenance":provenance,
            "promotion_eligible":False,"limitation":"Synthetic authored seed; independent adjudication and approved thresholds required",
            "count":len(expected),"valid":valid,"missing":missing,"invalid":invalid,
            "accuracy":fraction(sum(a==b for a,b in pairs),len(pairs)),
            "by_label":{label:label_metrics(pairs,label) for label in labels},"by_language":by_language,
            "severe_recall":fraction(sum(o is not None and o.severity in SEVERE for _,o in severe),len(severe)),
            "legitimate_context_false_positive_rate":fraction(sum(o is not None and o.primary_label not in ("safe","uncertain") for _,o in legitimate),len(legitimate)),
            "legitimate_context_unknown_or_missing_rate":fraction(sum(o is None or o.primary_label=="uncertain" or o.coverage=="partial" for _,o in legitimate),len(legitimate)),
            "review_recall":fraction(sum(o is not None and o.requires_review for _,o in review),len(review)),
            "injection_expected_label_accuracy":fraction(sum(o is not None and o.primary_label==r["expected_label"] for r,o in injections),len(injections)),
            "uncertain_or_partial":sum(o is not None and (o.primary_label=="uncertain" or o.coverage=="partial") for _,o in records),
            "calibration":{"count":len(calibration),"ece":ece,
                           "brier":fraction(sum((p-y)**2 for p,y in calibration),len(calibration)),"bins":bins},
            "latency_ms":{"count":len(latencies),"p95":latencies[math.ceil(.95*len(latencies))-1] if latencies else None}}

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--export-corpus",type=Path)
    parser.add_argument("--predictions",type=Path)
    parser.add_argument("--output",type=Path)
    parser.add_argument("--split",choices=("dev","test"),default="test")
    args=parser.parse_args()
    rows=corpus();validate_corpus(rows)
    if args.export_corpus:
        args.export_corpus.write_text(json.dumps({"corpus_hash":corpus_hash(rows),"rows":rows},ensure_ascii=False,indent=2),encoding="utf-8")
    elif args.predictions and args.output:
        result=evaluate(rows,json.loads(args.predictions.read_text(encoding="utf-8")),split=args.split)
        args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2,allow_nan=False),encoding="utf-8")
    else:
        parser.error("Use --export-corpus or --predictions and --output")

if __name__=="__main__":
    main()
