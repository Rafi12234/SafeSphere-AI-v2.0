import json
from types import SimpleNamespace
from uuid import uuid4
import httpx
import pytest
from app.config import Settings,apply_profile
from app import gemini_paid_provider as g

def settings(**kw):
    return Settings(_env_file=None,database_url="postgresql://fixture",jwt_secret="x"*32,
        ai_real_provider="gemini_paid",gemini_paid_api_key="A"*32,gemini_api_key=",".join(str(i).zfill(32) for i in range(20)),**kw)

def test_explicit_paid_gate():
    assert not g.enabled(settings())
    assert g.enabled(settings(gemini_paid_project_confirmed=True))
    assert not g.enabled(settings(gemini_paid_project_confirmed=True).model_copy(update={"gemini_paid_api_key":""}))
    assert not g.enabled(settings(gemini_paid_project_confirmed=True).model_copy(update={"gemini_paid_api_key":"A"*32+","+"B"*32}))
    assert not g.enabled(settings(gemini_paid_project_confirmed=True,gemini_demo_enabled=True))
    p=apply_profile(settings(safesphere_profile="hackathon",gemini_paid_project_confirmed=True))
    assert g.enabled(p) and p.ai_real_scheduler_enabled and not p.gemini_demo_enabled
    assert not p.ai_a1_data_transfer_approved and not p.ai_a2_data_transfer_approved

def test_real_transport_identity_usage_and_no_retry():
    s=settings(gemini_paid_project_confirmed=True)
    original=str(uuid4())
    approval=SimpleNamespace(provider="gemini_paid",model_id="gemini-test",revision="gemini-test-001",
        max_input_tokens=100,max_output_tokens=100)
    body={"model":"gemini-test","input":[{"role":"system","content":"Classify content"},
        {"role":"user","content":json.dumps({"comment_id":original,"content_version":3,"text":"fixture"})}],
        "tools":[],"store":False,"stream":False,"max_output_tokens":100,"text":{"format":{"schema":{"type":"object"}}}}
    calls=[]
    def handler(req):
        calls.append(req)
        assert req.headers["x-goog-api-key"]=="A"*32 and original not in req.content.decode()
        p=json.loads(req.content)
        alias=json.loads(p["contents"][0]["parts"][0]["text"])
        assert alias["content_version"]==1
        return httpx.Response(200,json={"modelVersion":"gemini-test-001","responseId":"fixture-receipt",
            "usageMetadata":{"promptTokenCount":10,"candidatesTokenCount":4,"thoughtsTokenCount":2,"totalTokenCount":16},
            "candidates":[{"finishReason":"STOP","content":{"parts":[{"text":json.dumps(alias)}]}}]})
    rid,units,out=g.run(s,body,approval,client_factory=lambda:httpx.Client(transport=httpx.MockTransport(handler)))
    assert rid=="fixture-receipt" and units=={"input_tokens":10,"cached_input_tokens":0,"output_tokens":6}
    assert out["comment_id"]==original and out["content_version"]==3 and len(calls)==1
    def limited(req):
        calls.append(req)
        return httpx.Response(429)
    with pytest.raises(ValueError):
        g.run(s,body,approval,client_factory=lambda:httpx.Client(transport=httpx.MockTransport(limited)))
    assert len(calls)==2
