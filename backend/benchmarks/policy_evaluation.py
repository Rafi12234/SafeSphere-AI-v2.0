"""Offline adjudicated retrieval/citation scoring; no generated ground truth or approval."""
import argparse,json
from pathlib import Path
def evaluate(cases,predictions,k=5):
    if not 1<=k<=10 or not cases or len(cases)>10000: raise ValueError("Bounded reviewed cases required")
    expected={c["id"]:c for c in cases}
    if len(expected)!=len(cases): raise ValueError("Duplicate case")
    observed={}
    for p in predictions:
        if p["id"] not in expected or p["id"] in observed: raise ValueError("Unexpected prediction")
        observed[p["id"]]=p
    recall=[];correct=total=unsupported=abstain_correct=abstain_total=0
    for ident,c in expected.items():
        p=observed.get(ident,{});gold=set(c["relevant_chunk_ids"])
        retrieved=p.get("retrieved_chunk_ids",[])[:k]
        if gold: recall.append(len(gold&set(retrieved))/len(gold))
        else:
            abstain_total+=1;abstain_correct+=int(p.get("abstained") is True and not p.get("citations"))
        allowed={(x["chunk_id"],x["quote"]) for x in c["verified_quotes"]}
        for citation in p.get("citations",[]):
            total+=1;correct+=int((citation["chunk_id"],citation["quote"]) in allowed)
        unsupported+=int(bool(p.get("unsupported_claims")) or (not gold and bool(p.get("citations"))))
    return {"cases":len(cases),"missing":len(cases)-len(observed),"recall_at_k":sum(recall)/len(recall) if recall else None,
        "citation_exactness":correct/total if total else None,"unsupported_case_rate":unsupported/len(cases),
        "abstention_accuracy":abstain_correct/abstain_total if abstain_total else None,"promotion_eligible":False}
def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("--cases",type=Path,required=True);p.add_argument("--predictions",type=Path,required=True)
    a=p.parse_args();print(json.dumps(evaluate(json.loads(a.cases.read_text()),json.loads(a.predictions.read_text())),indent=2))
if __name__=="__main__":main()
