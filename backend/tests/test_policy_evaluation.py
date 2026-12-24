from benchmarks.policy_evaluation import evaluate
def test_missing_and_false_citation_are_not_success():
    cases=[{"id":"a","relevant_chunk_ids":["c"],"verified_quotes":[{"chunk_id":"c","quote":"exact"}]},
        {"id":"b","relevant_chunk_ids":[],"verified_quotes":[]}]
    result=evaluate(cases,[{"id":"a","retrieved_chunk_ids":["c"],"citations":[{"chunk_id":"c","quote":"fabricated"}]},
        {"id":"b","citations":[],"abstained":True}])
    assert result["recall_at_k"]==1 and result["citation_exactness"]==0 and result["abstention_accuracy"]==1
    assert not result["promotion_eligible"]
