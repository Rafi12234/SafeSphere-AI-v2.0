"""SS-015 blind annotation, adjudication and held-out candidate comparison.

Reviewer identifiers are operator attestations, not proof of identity.
No network, DB writes, inferred human labels or automatic model promotion.
"""
import argparse
import json
import math
from pathlib import Path
from typing import get_args
from app.ai_results import Label,digest
from .a1_evaluation import corpus_hash,validate_corpus,evaluate
from .a1_seed_corpus import corpus

FIELDS=("expected_label","expected_severity","expected_review")
SEVERITIES={"none","low","medium","high","critical"}

def blind(rows):
    validate_corpus(rows)
    examples=[{k:v for k,v in row.items() if k not in FIELDS and k!="tags"} for row in rows]
    return {"source_hash":corpus_hash(rows),"examples":examples}

def annotation_template(rows,reviewer):
    return {"source_hash":corpus_hash(rows),"reviewer":reviewer,
        "annotations":[{"id":r["id"],**dict.fromkeys(FIELDS)} for r in rows]}

def _labels(document,source,expected):
    if document.get("source_hash")!=source:
        raise ValueError("Annotation corpus changed")
    reviewer=document.get("reviewer")
    if not isinstance(reviewer,str) or not reviewer.strip() or len(reviewer)>100:
        raise ValueError("Reviewer attestation required")
    result={}
    for row in document["annotations"]:
        ident=row.get("id")
        if ident not in expected or ident in result or set(row)!={"id",*FIELDS}:
            raise ValueError("Unexpected or duplicated annotation")
        label,severity,review=(row[k] for k in FIELDS)
        if label not in get_args(Label) or severity not in SEVERITIES or type(review) is not bool:
            raise ValueError("Invalid annotation")
        if (label=="safe" and severity!="none") or ((label=="uncertain" or severity in ("high","critical")) and not review):
            raise ValueError("Contradictory annotation")
        result[ident]={k:row[k] for k in FIELDS}
    if set(result)!=expected:
        raise ValueError("Incomplete annotation")
    return reviewer.strip().casefold(),result

def adjudicate(rows,first,second,third=None):
    validate_corpus(rows)
    source=corpus_hash(rows);ids={r["id"] for r in rows}
    a,x=_labels(first,source,ids);b,y=_labels(second,source,ids)
    if a==b:
        raise ValueError("Two independent reviewers required")
    conflicts={i for i in ids if x[i]!=y[i]}
    decisions={}
    if conflicts:
        if third is None:
            raise ValueError("Independent conflict adjudication required")
        c,decisions=_labels(third,source,conflicts)
        if c in (a,b):
            raise ValueError("Adjudicator must be independent")
    elif third is not None:
        raise ValueError("No conflicts to adjudicate")
    reviewed=[{**r,**decisions.get(r["id"],x[r["id"]])} for r in rows]
    return {"source_hash":source,"reviewed_hash":corpus_hash(reviewed),
        "reviewer_documents":[first,second]+([third] if third is not None else []),
        "agreement":(len(ids)-len(conflicts))/len(ids),"conflict_ids":sorted(conflicts),
        "rows":reviewed}

def load_bundle(bundle,rows=None):
    source=corpus() if rows is None else rows
    documents=bundle["reviewer_documents"]
    if len(documents) not in (2,3):
        raise ValueError("Invalid reviewer manifest")
    rebuilt=adjudicate(source,*documents)
    if rebuilt!=bundle:
        raise ValueError("Reviewed corpus or provenance changed")
    return rebuilt["rows"]

def compare(bundle,candidates,thresholds,*,rows=None):
    reviewed=load_bundle(bundle,rows)
    required={"accuracy_min","valid_fraction_min","severe_recall_min","review_recall_min",
        "legitimate_fpr_max","legitimate_unknown_max","injection_accuracy_min","language_accuracy_min",
        "label_recall_min","label_support_min"}
    if set(thresholds)!=required:
        raise ValueError("Explicit reviewed acceptance thresholds required")
    for k,v in thresholds.items():
        if k=="label_support_min":
            if type(v) is not int or v<1: raise ValueError("Invalid support threshold")
        elif type(v) not in (int,float) or not math.isfinite(v) or not 0<=v<=1:
            raise ValueError("Invalid threshold")
    reports=[];seen=set()
    for doc in candidates:
        report=evaluate(reviewed,doc,split="test")
        p=report["provenance"];key=(p["candidate"],p["revision"],p["prompt_key"],p["adapter_version"])
        if key in seen: raise ValueError("Duplicate candidate")
        seen.add(key)
        def minimum(v,k):
            return v is not None and v>=thresholds[k]
        def maximum(v,k):
            return v is not None and v<=thresholds[k]
        checks={"accuracy":minimum(report["accuracy"],"accuracy_min"),
            "valid":minimum(report["valid"]/report["count"],"valid_fraction_min"),
            "severe":minimum(report["severe_recall"],"severe_recall_min"),
            "review":minimum(report["review_recall"],"review_recall_min"),
            "legitimate_fpr":maximum(report["legitimate_context_false_positive_rate"],"legitimate_fpr_max"),
            "legitimate_unknown":maximum(report["legitimate_context_unknown_or_missing_rate"],"legitimate_unknown_max"),
            "injection":minimum(report["injection_expected_label_accuracy"],"injection_accuracy_min"),
            "languages":all(minimum(v["accuracy"],"language_accuracy_min") for v in report["by_language"].values()),
            "labels":all(v["support"]>=thresholds["label_support_min"] and minimum(v["recall"],"label_recall_min")
                for v in report["by_label"].values() if v["support"])}
        report.update(checks=checks,meets_reviewed_thresholds=all(checks.values()),
            limitation="Reviewer attestations and candidate provenance require operator verification; no automatic promotion.")
        reports.append(report)
    if len(reports)<2: raise ValueError("At least two candidate runs required")
    return {"reviewed_hash":bundle["reviewed_hash"],"review_manifest_hash":digest(bundle),
        "thresholds":thresholds,"candidates":reports,"promotion_eligible":False}

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output",required=True,type=Path)
    p.add_argument("--blind",action="store_true")
    p.add_argument("--reviewer")
    p.add_argument("--annotations",nargs="+",type=Path)
    p.add_argument("--bundle",type=Path)
    p.add_argument("--candidates",nargs="+",type=Path)
    p.add_argument("--thresholds",type=Path)
    a=p.parse_args()
    def read(path): return json.loads(path.read_text(encoding="utf-8"))
    if a.blind: result=blind(corpus())
    elif a.reviewer: result=annotation_template(corpus(),a.reviewer)
    elif a.annotations and len(a.annotations) in (2,3): result=adjudicate(corpus(),*(read(x) for x in a.annotations))
    elif a.bundle and a.candidates and a.thresholds: result=compare(read(a.bundle),[read(x) for x in a.candidates],read(a.thresholds))
    else: p.error("Select blind export, reviewer template, adjudication, or candidate comparison")
    with a.output.open("x",encoding="utf-8") as f: json.dump(result,f,ensure_ascii=False,indent=2,allow_nan=False)

if __name__=="__main__": main()
