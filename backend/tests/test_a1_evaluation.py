"""Evaluation integrity checks using fabricated contract outputs, not model results."""
import pytest
from benchmarks.a1_seed_corpus import corpus
from app.ai_text import normalize
from benchmarks.a1_evaluation import corpus_hash,validate_corpus,evaluate

def doc(rows,predictions):
    return {"corpus_hash":corpus_hash(rows),"provenance":{"kind":"synthetic_contract","candidate":"fixture",
        "revision":"1","prompt_key":"fixture","policy_key":"fixture","adapter_version":"fixture"},"predictions":predictions}

def prediction(row,**changes):
    label=row["expected_label"]
    message=normalize(row["text"])
    spans=[] if label in ("safe","uncertain") else [{"start":0,"end":len(message),"quote":message}]
    return {"id":row["id"],"confidence":0.9,"latency_ms":1,"output":{
        "comment_id":row["id"],"content_version":1,"stage":"text","language":row["language"],"primary_label":label,
        "labels":[label],"severity":row["expected_severity"],"explanation":"Synthetic expected-label fixture",
        "coverage":"complete","requires_review":row["expected_review"],"target_type":"unknown",
        "speech_context":"unknown","uncertainty":"medium" if label=="uncertain" else "low",
        "context_required":False,"evidence_spans":spans,**changes}}

def test_seed_integrity_and_metrics():
    rows=corpus();validate_corpus(rows)
    test=[r for r in rows if r["split"]=="test"]
    assert len(test)>=20 and {r["language"] for r in test}=={"bn","en","mixed","banglish"}
    result=evaluate(rows,doc(rows,[prediction(r) for r in test]))
    assert result["valid"]==len(test) and result["accuracy"]==1
    assert result["severe_recall"]==1 and result["legitimate_context_false_positive_rate"]==0
    assert result["calibration"]["count"]==len(test)
    assert not result["promotion_eligible"]

def test_invalid_missing_and_leakage_not_hidden():
    rows=corpus();test=[r for r in rows if r["split"]=="test"]
    preds=[prediction(r) for r in test[:-1]]
    preds[0]["output"]["comment_id"]="invalid"
    result=evaluate(rows,doc(rows,preds))
    assert result["missing"]==1 and result["invalid"]==1 and result["accuracy"]<1
    with pytest.raises(ValueError,match="Duplicate"):
        evaluate(rows,doc(rows,[preds[0],preds[0]]))
    with pytest.raises(ValueError,match="wrong-split"):
        evaluate(rows,doc(rows,[prediction(next(r for r in rows if r["split"]=="dev"))]))
    with pytest.raises(ValueError,match="hash"):
        evaluate(rows,{**doc(rows,[]),"corpus_hash":"wrong"})
    leaked=[dict(r) for r in rows]
    leaked[-1]["group"]=leaked[0]["group"]
    with pytest.raises(ValueError,match="leakage"):
        validate_corpus(leaked)
