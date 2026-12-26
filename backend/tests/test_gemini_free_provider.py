import json
from types import SimpleNamespace
from uuid import uuid4
import httpx,pytest
from app import gemini_free_provider as g
from app.config import Settings,apply_profile

def settings():
    return apply_profile(Settings(_env_file=None,database_url="postgresql://fixture",jwt_secret="x"*32,
        safesphere_profile="hackathon",ai_real_provider="gemini_free",gemini_free_real_content_enabled=True,
        gemini_api_key="A"*32+","+"B"*32,
        ai_a2_decoder_isolation_approved=True,
        gemini_model="gemini-test",gemini_expected_model_version="gemini-test-001"))

def test_free_profile_and_real_comment_projection(monkeypatch):
    from app import gemini_project_scheduler
    monkeypatch.setattr(gemini_project_scheduler,"claim_project",lambda *a:("project-two","B"*32))
    monkeypatch.setattr(gemini_project_scheduler,"release_project",lambda *a:None)
    s=settings();assert g.enabled(s) and s.ai_real_scheduler_enabled and not s.gemini_demo_enabled
    assert not g.enabled(s.model_copy(update={"safesphere_profile":"advanced"}))
    ident=str(uuid4());data={"comment_id":ident,"content_version":2,"text":"You are a rude person",
        "post_caption":"Private caption","parent_text":"Private parent","parent_missing":False,"context_truncated":False}
    body={"model":"gemini-test","input":[{"role":"system","content":"Classify"},{"role":"user","content":json.dumps(data)}],
        "tools":[],"store":False,"stream":False,"max_output_tokens":2048,"text":{"format":{"schema":{"type":"object"}}}}
    approval=SimpleNamespace(provider="gemini_free",revision="gemini-test-001",max_input_tokens=65536,max_output_tokens=2048)
    calls=[]
    def handler(req):
        calls.append(req)
        assert req.headers["x-goog-api-key"]=="B"*32
        raw=req.content.decode()
        assert ident not in raw and "Private caption" not in raw and "Private parent" not in raw and data["text"] in raw
        out=json.loads(json.loads(raw)["contents"][0]["parts"][0]["text"])
        return httpx.Response(200,json={"modelVersion":"gemini-test-001","responseId":"real-fixture-receipt","usageMetadata":{"promptTokenCount":10,"candidatesTokenCount":4,"totalTokenCount":14},
            "candidates":[{"finishReason":"STOP","content":{"parts":[{"text":json.dumps(out)}]}}]})
    rid,units,result=g.run(object(),s,body,approval,uuid4(),client_factory=lambda:httpx.Client(transport=httpx.MockTransport(handler)))
    assert rid=="real-fixture-receipt" and result["comment_id"]==ident and result["content_version"]==2
    def quota(req):
        calls.append(req);return httpx.Response(429,headers={"Retry-After":"7"})
    cooled=[]
    monkeypatch.setattr(gemini_project_scheduler,"cool_project",lambda *a:cooled.append(a[1:]))
    with pytest.raises(g.Rejected) as rejected:
        g.run(object(),s,body,approval,uuid4(),client_factory=lambda:httpx.Client(transport=httpx.MockTransport(quota)))
    assert rejected.value.delay==7 and rejected.value.retryable
    assert len(calls)==2 and cooled[0][0]=="project-two" and cooled[0][2]==7
    data["text"]="Contact user@example.com";body["input"][1]["content"]=json.dumps(data)
    with pytest.raises(ValueError):g.project_content(body)


@pytest.mark.parametrize("stage",["image","gif","video"])
def test_real_media_projection_preserves_only_frame_payload(stage):
    ident=str(uuid4())
    original={"comment_id":ident,"content_version":5,"stage":stage,"context":{"text":"Rude language",
        "post_caption":"Hidden caption","parent_text":"Hidden parent"},"manifest":{"frames":[{"index":0,"timestamp_ms":0}],
        "ocr":[{"text":"Hidden OCR"}],"transcript":[{"text":"Hidden transcript"}]},"partial_input":False}
    body={"model":"gemini-test","input":[{"role":"system","content":"Classify"},
        {"role":"user","content":[{"type":"input_text","text":json.dumps(original)},
            {"type":"input_text","text":"Frame index 0"},{"type":"input_image","image_url":"data:image/jpeg;base64,YWJj"}]}]}
    projected,restore=g.project_content(body)
    data=json.loads(projected["input"][1]["content"][0]["text"])
    assert data["comment_id"]!=ident and data["partial_input"] is True
    assert data["context"]["text"]=="Rude language" and data["context"]["post_caption"]==""
    assert "ocr" not in data["manifest"] and "transcript" not in data["manifest"]
    assert projected["input"][1]["content"][2]["image_url"]=="data:image/jpeg;base64,YWJj"
    assert restore(data)["comment_id"]==ident and original["content_version"]==5


def test_real_content_provider_accepts_current_ai_studio_auth_key():
    s=settings().model_copy(update={"gemini_api_key":"AQ."+"A"*50})
    assert g.enabled(s)


def test_keyring_builds_stable_internal_slots_without_project_ids():
    s=settings()
    slots=g.project_keyring(s)
    assert [key for _,key in slots]==["A"*32,"B"*32]
    assert len({slot for slot,_ in slots})==2
    assert all(slot.startswith("key-") and len(slot)==24 for slot,_ in slots)
    assert g.project_keyring(s)==slots
    # A single key also works; no project-ID environment variable is needed.
    single=s.model_copy(update={"gemini_api_key":"AQ."+"A"*50})
    assert [key for _,key in g.project_keyring(single)]==["AQ."+"A"*50]


def test_rejected_reads_google_retry_info_without_a_retry_after_header():
    rejection=g.Rejected(403,error_body={"error":{"status":"RESOURCE_EXHAUSTED","details":[
        {"@type":"type.googleapis.com/google.rpc.RetryInfo","retryDelay":"23.5s"}]}})
    assert rejection.retryable and rejection.delay==24 and not rejection.disable_project


def test_key_pool_status_never_writes_or_locks_rows(monkeypatch):
    from datetime import datetime, timezone
    from app import gemini_project_scheduler as scheduler

    s = settings()
    slots = scheduler.keyring(s)
    now = datetime.now(timezone.utc)
    calls = []

    class ReadOnlySession:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def execute(self, statement, params):
            sql = str(statement).lower()
            calls.append(sql)
            assert sql.lstrip().startswith("select")
            assert not any(word in sql for word in ("insert ", "update ", "delete ", "for update"))
            assert params["project_ids"] == [slot for slot, _ in slots]
            return self

        def mappings(self):
            return self

        def all(self):
            return [
                {"project_id": slot, "active_reservation_id": None,
                 "disabled_reason": None, "cooldown_until": None,
                 "last_started_at": None, "server_now": now}
                for slot, _ in slots
            ]

    monkeypatch.setattr(scheduler, "Session", lambda engine: ReadOnlySession())
    assert scheduler.project_pool_status(object(), s) == {
        "configured": 2, "available": 2, "busy": 0,
        "cooling_down": 0, "disabled": 0, "next_available_seconds": None,
    }
    assert len(calls) == 1


def test_registered_keys_are_not_upserted_by_dispatcher():
    from app import gemini_project_scheduler as scheduler

    entries = scheduler.keyring(settings())
    calls = []

    class ExistingSlots:
        def execute(self, statement, params):
            sql = str(statement).lower()
            calls.append(sql)
            assert "insert into" not in sql
            return self

        def scalars(self):
            return [slot for slot, _ in entries]

    scheduler._sync_projects(ExistingSlots(), entries)
    assert len(calls) == 2
    assert "skip locked" in calls[1]


def test_quota_failure_falls_back_to_another_project_immediately(monkeypatch):
    from app import gemini_project_scheduler
    s=settings()
    first,second=gemini_project_scheduler.keyring(s)
    excluded_seen=[]
    def claim(engine,settings,reservation,excluded=()):
        excluded_seen.append(tuple(excluded))
        return next((entry for entry in (first,second) if entry[0] not in excluded),None)
    monkeypatch.setattr(gemini_project_scheduler,"claim_project",claim)
    cooled=[]
    released=[]
    monkeypatch.setattr(gemini_project_scheduler,"cool_project",
        lambda engine,project,reservation,delay:cooled.append((project,delay)))
    monkeypatch.setattr(gemini_project_scheduler,"release_project",
        lambda engine,project,reservation:released.append(project))
    ident=str(uuid4())
    data={"comment_id":ident,"content_version":2,"text":"A rude comment"}
    body={"model":"gemini-test","input":[{"role":"system","content":"Classify"},
        {"role":"user","content":json.dumps(data)}],"tools":[],"store":False,"stream":False,
        "max_output_tokens":2048,"text":{"format":{"schema":{"type":"object"}}}}
    approval=SimpleNamespace(provider="gemini_free",revision="gemini-test-001",
        max_input_tokens=65536,max_output_tokens=2048)
    used=[]
    def handler(req):
        key=req.headers["x-goog-api-key"];used.append(key)
        if key==first[1]:
            return httpx.Response(429,headers={"Retry-After":"2"})
        output=json.loads(json.loads(req.content.decode())["contents"][0]["parts"][0]["text"])
        return httpx.Response(200,json={"modelVersion":"gemini-test-001","responseId":"fallback-receipt",
            "usageMetadata":{"promptTokenCount":10,"candidatesTokenCount":4,"totalTokenCount":14},
            "candidates":[{"finishReason":"STOP","content":{"parts":[{"text":json.dumps(output)}]}}]})
    rid,units,result=g.run(object(),s,body,approval,uuid4(),
        client_factory=lambda:httpx.Client(transport=httpx.MockTransport(handler)))
    assert rid=="fallback-receipt" and result["comment_id"]==ident
    assert used==[first[1],second[1]]
    assert cooled==[(first[0],2)]
    assert released==[second[0]]
    assert excluded_seen[1]==(first[0],)


def test_invalid_key_falls_back_to_another_project(monkeypatch):
    from app import gemini_project_scheduler
    s=settings()
    first,second=gemini_project_scheduler.keyring(s)
    def claim(engine,settings,reservation,excluded=()):
        return next((entry for entry in (first,second) if entry[0] not in excluded),None)
    monkeypatch.setattr(gemini_project_scheduler,"claim_project",claim)
    disabled=[]
    released=[]
    monkeypatch.setattr(gemini_project_scheduler,"disable_project",
        lambda engine,project,reservation,reason:disabled.append(project))
    monkeypatch.setattr(gemini_project_scheduler,"release_project",
        lambda engine,project,reservation:released.append(project))
    ident=str(uuid4())
    data={"comment_id":ident,"content_version":2,"text":"A rude comment"}
    body={"model":"gemini-test","input":[{"role":"system","content":"Classify"},
        {"role":"user","content":json.dumps(data)}],"tools":[],"store":False,"stream":False,
        "max_output_tokens":2048,"text":{"format":{"schema":{"type":"object"}}}}
    approval=SimpleNamespace(provider="gemini_free",revision="gemini-test-001",
        max_input_tokens=65536,max_output_tokens=2048)
    used=[]
    def handler(req):
        key=req.headers["x-goog-api-key"];used.append(key)
        if key==first[1]:
            return httpx.Response(401,json={"error":{"status":"UNAUTHENTICATED"}})
        output=json.loads(json.loads(req.content.decode())["contents"][0]["parts"][0]["text"])
        return httpx.Response(200,json={"modelVersion":"gemini-test-001","responseId":"invalid-key-fallback",
            "usageMetadata":{"promptTokenCount":10,"candidatesTokenCount":4,"totalTokenCount":14},
            "candidates":[{"finishReason":"STOP","content":{"parts":[{"text":json.dumps(output)}]}}]})
    rid,units,result=g.run(object(),s,body,approval,uuid4(),
        client_factory=lambda:httpx.Client(transport=httpx.MockTransport(handler)))
    assert rid=="invalid-key-fallback" and result["comment_id"]==ident
    assert used==[first[1],second[1]]
    assert disabled==[first[0]]
    assert released==[second[0]]


def test_keyring_accepts_eighteen_independent_projects():
    s=settings().model_copy(update={"gemini_api_key":",".join("K"*20+str(i).zfill(4) for i in range(18))})
    slots=g.project_keyring(s)
    assert len(slots)==18
    assert len({slot for slot,_ in slots})==18



def test_keyring_rejects_more_than_eighteen_real_content_keys():
    s=settings().model_copy(update={"gemini_api_key":",".join("K"*20+str(i).zfill(4) for i in range(19))})
    with pytest.raises(ValueError,match="18"):
        g.project_keyring(s)



def test_media_safe_result_becomes_reviewable_uncertain_output():
    from app.ai_media_contract import MediaStageOutput
    original={"comment_id":str(uuid4()),"content_version":1,"stage":"image","language":"unknown",
        "primary_label":"safe","labels":["safe"],"severity":"none","explanation":"No harmful content visible.",
        "coverage":"complete","requires_review":False,"observations":[
            {"frame_index":0,"observation":"A bowl of food is visible.","visible_text":""}],
        "uncertainty":"low"}
    restored=g.restore_result(original,lambda value:value,media_input=True)
    validated=MediaStageOutput.model_validate(restored)
    assert validated.primary_label=="uncertain"
    assert validated.labels==["uncertain"]
    assert validated.coverage=="partial" and validated.requires_review is True
    assert validated.uncertainty=="high"
    assert original["primary_label"]=="safe" and original["coverage"]=="complete"


def test_context_required_text_result_becomes_reviewable_uncertain_output():
    from app.ai_text import TextStageOutput
    original={"comment_id":str(uuid4()),"content_version":1,"stage":"text","language":"en",
        "primary_label":"safe","labels":["safe"],"severity":"none","explanation":"No harmful text found.",
        "coverage":"complete","requires_review":False,"target_type":"none","speech_context":"neutral",
        "uncertainty":"low","context_required":True,"evidence_spans":[]}
    restored=g.restore_result(original,lambda value:value,media_input=False)
    validated=TextStageOutput.model_validate(restored)
    assert validated.primary_label=="uncertain"
    assert validated.labels==["uncertain"]
    assert validated.coverage=="partial" and validated.requires_review is True
    assert validated.uncertainty=="high"
    assert original["primary_label"]=="safe" and original["coverage"]=="complete"


def test_complete_safe_text_result_is_not_changed():
    original={"comment_id":str(uuid4()),"coverage":"complete","requires_review":False,
        "primary_label":"safe","labels":["safe"],"severity":"none","context_required":False}
    restored=g.restore_result(original,lambda value:value,media_input=False)
    assert restored["primary_label"]=="safe" and restored["coverage"]=="complete"
