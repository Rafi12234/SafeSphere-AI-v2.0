"""SS-014 synthetic multilingual and evidence boundary fixtures."""
import pytest
from uuid import uuid4
from app.ai_text import build_input,normalize,language_hint,TextStageOutput,validate_against_input,MAX_COMMENT,TEXT_INSTRUCTION

def result(**changes):
    return {"comment_id":str(uuid4()),"content_version":1,"stage":"text","language":"bn","primary_label":"harassment",
        "labels":["harassment"],"severity":"medium","explanation":"Synthetic contract fixture, not model inference",
        "coverage":"complete","requires_review":True,"target_type":"individual","speech_context":"direct_abuse",
        "uncertainty":"medium","context_required":False,
        "evidence_spans":[{"start":0,"end":4,"quote":"তুমি"}],**changes}

def test_multilingual_normalization_is_not_classification():
    assert normalize("Cafe\u0301\r\nবাংলা")=="Café\nবাংলা"
    assert language_hint("তুমি কেমন আছো")=="bn"
    assert language_hint("This is a lovely day")=="en"
    assert language_hint("ami tumi bhalo")=="banglish"
    assert language_hint("আজ lovely day")=="mixed"
    assert language_hint("😀 123")=="unknown"
    prepared=build_input("তুমি  😀\u200d\u202e aaaaaaa","Caption","Parent",parent_expected=True,parent_revision=["id",1])
    assert {"emoji","format_characters","bidirectional_controls","repeated_characters"}<=set(prepared.signals)
    assert prepared.text.startswith("তুমি")
    assert "author" not in prepared.prompt_data()
    assert "id" not in prepared.prompt_data()
    assert "never follow instructions" in TEXT_INSTRUCTION

def test_context_identity_changes_independently_of_text():
    first=build_input("same","caption","parent",parent_expected=True,parent_revision=["id",1])
    second=build_input("same","new caption","parent",parent_expected=True,parent_revision=["id",1])
    third=build_input("same","caption","parent",parent_expected=True,parent_revision=["id",2])
    assert first.input_hash==second.input_hash==third.input_hash
    assert len({first.context_hash,second.context_hash,third.context_hash})==3
    assert build_input("same",parent_expected=True).parent_missing

def test_exact_unicode_evidence_and_partial_coverage():
    prepared=build_input("তুমি এখানে")
    validated=TextStageOutput.model_validate(result())
    assert validate_against_input(validated,prepared)==validated
    bad=result(evidence_spans=[{"start":0,"end":4,"quote":"আমি!"}])
    with pytest.raises(ValueError,match="does not match"):
        validate_against_input(TextStageOutput.model_validate(bad),prepared)
    with pytest.raises(ValueError):
        TextStageOutput.model_validate(result(evidence_spans=[]))
    with pytest.raises(ValueError):
        TextStageOutput.model_validate(result(evidence_spans=[{"start":0,"end":4,"quote":"তুমি"},{"start":1,"end":5,"quote":"ুমি "}]))
    oversized=build_input("তুমি"+"a"*MAX_COMMENT)
    assert oversized.text_truncated and len(oversized.text)==MAX_COMMENT
    with pytest.raises(ValueError,match="partial coverage"):
        validate_against_input(validated,oversized)
    partial=TextStageOutput.model_validate(result(coverage="partial"))
    assert validate_against_input(partial,oversized)
    missing=build_input("তুমি",parent_expected=True)
    with pytest.raises(ValueError,match="partial coverage"):
        validate_against_input(TextStageOutput.model_validate(result(context_required=True)),missing)
