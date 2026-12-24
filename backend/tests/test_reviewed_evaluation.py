import copy
import pytest
from benchmarks.a1_seed_corpus import corpus
from benchmarks.reviewed_evaluation import blind,annotation_template,adjudicate,load_bundle,compare

def labels(rows,name):
    d=annotation_template(rows,name)
    for a,r in zip(d["annotations"],rows):
        for k in ("expected_label","expected_severity","expected_review"): a[k]=r[k]
    return d

def test_independent_adjudication_and_tamper_detection():
    rows=corpus();a=labels(rows,"synthetic-review-a");b=labels(rows,"synthetic-review-b")
    assert "expected_label" not in blind(rows)["examples"][0]
    with pytest.raises(ValueError): adjudicate(rows,a,a)
    b["annotations"][0].update(expected_label="uncertain",expected_severity="low",expected_review=True)
    with pytest.raises(ValueError): adjudicate(rows,a,b)
    third=labels(rows,"synthetic-review-c");third["annotations"]=third["annotations"][:1]
    bundle=adjudicate(rows,a,b,third)
    assert len(bundle["conflict_ids"])==1 and load_bundle(bundle)==rows
    altered=copy.deepcopy(bundle);altered["rows"][0]["text"]="tampered"
    with pytest.raises(ValueError): load_bundle(altered)

def test_comparison_does_not_promote_or_hide_missing():
    rows=corpus();bundle=adjudicate(rows,labels(rows,"a"),labels(rows,"b"))
    def candidate(name):
        return {"corpus_hash":bundle["reviewed_hash"],"provenance":{"kind":"synthetic_contract","candidate":name,
            "revision":"test","prompt_key":"p","policy_key":"p","adapter_version":"test"},"predictions":[]}
    t={k:0.9 for k in ("accuracy_min","valid_fraction_min","severe_recall_min","review_recall_min",
        "injection_accuracy_min","language_accuracy_min","label_recall_min")}
    t.update(legitimate_fpr_max=0.1,legitimate_unknown_max=0.1,label_support_min=1)
    report=compare(bundle,[candidate("a"),candidate("b")],t)
    assert not report["promotion_eligible"]
    assert all(not r["meets_reviewed_thresholds"] and r["valid"]==0 for r in report["candidates"])
