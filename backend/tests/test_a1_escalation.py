from types import SimpleNamespace
from uuid import uuid4
from app.a1_escalation import needed,choose,partial
from app.ai_text import TextStageOutput
from test_a1_provider import result

def test_escalation_is_conservative_and_requires_review():
    ident=SimpleNamespace(comment_id=uuid4(),content_version=1)
    safe=result(ident)
    uncertain={**safe,"primary_label":"uncertain","labels":["uncertain"],"severity":"low","uncertainty":"high","requires_review":True}
    threat={**safe,"primary_label":"threat","labels":["threat"],"severity":"high","requires_review":True,
        "speech_context":"direct_abuse","target_type":"individual","evidence_spans":[{"start":0,"end":4,"quote":"test"}]}
    assert not needed(safe) and needed(uncertain) and needed(threat)
    assert choose(threat,safe)["primary_label"]=="threat"
    assert choose(uncertain,threat)["primary_label"]=="threat"
    assert choose(safe,uncertain)["requires_review"]
    assert TextStageOutput.model_validate(partial(uncertain)).coverage=="partial"
