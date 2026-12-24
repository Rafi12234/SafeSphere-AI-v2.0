import pytest
from app.a4_provider import validate
def test_a4_cannot_omit_evidence_or_invent_citations():
    manifest={"evidence":[{"id":"e1"},{"id":"e2"}],"citations":[{"source":{"id":"c1"}}]}
    good={"evidence_ids":["e1","e2"],"citation_ids":["c1"],"focus":["human_review"]}
    assert validate(good,manifest)==good
    with pytest.raises(ValueError):validate({**good,"citation_ids":["c2"]},manifest)
    with pytest.raises(ValueError):validate({**good,"evidence_ids":["e1"]},manifest)
    with pytest.raises(ValueError):validate({**good,"focus":["declare_guilt"]},manifest)
