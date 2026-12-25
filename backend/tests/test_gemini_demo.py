"""Mock HTTP only. No Google key, external calls, or real Page data."""
from types import SimpleNamespace
from dataclasses import replace
from datetime import datetime,timezone
import json,httpx,pytest
from app import gemini_demo_transport as g
from benchmarks.gemini_demo import fixture

def settings(**kwargs):
    return SimpleNamespace(**{"gemini_demo_enabled":True,"gemini_free_project_confirmed":True,
        "gemini_api_key":"A"*32+","+"B"*32,"gemini_model":"gemini-fixture",
        "gemini_expected_model_version":"gemini-fixture","gemini_demo_rpm":10,"gemini_demo_rpd":20,
        "gemini_demo_tpm":1000000,**kwargs})
def response():
    return {"responseId":"gemini-receipt","modelVersion":"gemini-fixture",
        "usageMetadata":{"promptTokenCount":30,"candidatesTokenCount":10,"thoughtsTokenCount":5,"cachedContentTokenCount":2,"totalTokenCount":45},
        "candidates":[{"finishReason":"STOP","content":{"parts":[{"thought":True,"text":"not retained"},{"text":'{"ok":true}'}]}}]}
def body():
    return fixture("text","gemini-fixture")[0]
def factory(handler):return lambda:httpx.Client(transport=httpx.MockTransport(handler))
def test_key_list_and_explicit_replacement(tmp_path):
    s=settings();guard=g.Guard(tmp_path/"quota.db",s);seen=[]
    def handler(req):
        seen.append(req.headers["x-goog-api-key"])
        assert str(req.url)==g.ROOT+"gemini-fixture:generateContent"
        data=json.loads(req.content);assert data["generationConfig"]["responseMimeType"]=="application/json"
        assert "tools" not in data and "systemInstruction" in data
        if len(seen)==1:return httpx.Response(400,json={"error":{"details":[{"@type":"type.googleapis.com/google.rpc.ErrorInfo","reason":"API_KEY_INVALID","domain":"googleapis.com"}]}})
        return httpx.Response(200,json=response())
    ident,usage,value=g.dispatch(s,guard,body(),34816,client_factory=factory(handler))
    assert len(seen)==2 and ident=="gemini-receipt" and value=={"ok":True}
    assert usage=={"input_tokens":28,"cached_input_tokens":2,"output_tokens":10,"reasoning_tokens":5}
    assert len(g.keys(settings(gemini_api_key=",".join(["K"+str(i).zfill(31) for i in range(100)]))))==100
    assert len(g.keys(settings(gemini_api_key="A"*32+","+"A"*32)))==1
@pytest.mark.parametrize("status",[429,403,503])
def test_never_switch_on_throttle_denial_or_overload(tmp_path,status):
    s=settings();guard=g.Guard(tmp_path/"quota.db",s);seen=[]
    def handler(req):
        seen.append(req)
        return httpx.Response(status,json={"error":{"message":"not logged"}},headers={"Retry-After":"120"})
    with pytest.raises(g.Blocked):g.dispatch(s,guard,body(),34816,client_factory=factory(handler))
    assert len(seen)==1
    if status in (429,503):
        with pytest.raises(g.Blocked):g.Guard(tmp_path/"quota.db",s).claim(34816)
def test_timeout_blocks_all_future_dispatch(tmp_path):
    s=settings();guard=g.Guard(tmp_path/"quota.db",s)
    def handler(req):raise httpx.ReadTimeout("fixture")
    with pytest.raises(g.Ambiguous):g.dispatch(s,guard,body(),34816,client_factory=factory(handler))
    with pytest.raises(g.Ambiguous):g.Guard(tmp_path/"quota.db",s).claim(1)
def test_shared_limits_and_restart(tmp_path):
    s=settings(gemini_demo_rpm=2,gemini_demo_rpd=2,gemini_demo_tpm=100)
    path=tmp_path/"quota.db";guard=g.Guard(path,s);now=1800000000
    guard.finish(guard.claim(60,now),"completed")
    with pytest.raises(g.Quota):guard.claim(60,now+1)
    guard.finish(guard.claim(60,now+61),"completed")
    with pytest.raises(g.Quota):g.Guard(path,s).claim(1,now+122)
def test_real_stage_builders_and_generated_frames():
    for stage in ("text","image","gif","video","report","copilot"):
        b,validate,bound=fixture(stage,"gemini-fixture")
        payload=g.request(b)
        parts=payload["contents"][0]["parts"]
        assert bool([x for x in parts if "inlineData" in x])==(stage in ("image","gif","video"))
        assert "responseJsonSchema" in payload["generationConfig"] and bound>0
def test_safety_and_identity():
    raw=response();raw["candidates"][0]["finishReason"]="SAFETY"
    assert g.decode(raw,"gemini-fixture")[2] is None
    with pytest.raises(g.Ambiguous):g.decode(raw,"gemini-other")


def test_current_ai_studio_aq_auth_key_list_is_accepted():
    auth_keys=["AQ."+f"{i:02d}"+"A"*48 for i in range(18)]
    assert len(g.keys(settings(gemini_api_key=",".join(auth_keys))))==18
    assert g.keys(settings(gemini_api_key="AQ."+"A"*50))==("AQ."+"A"*50,)
    with pytest.raises(g.Blocked):
        g.keys(settings(gemini_api_key="AQ."+"A"*49))
    with pytest.raises(g.Blocked):
        g.keys(settings(gemini_api_key="AQ."+"A"*49+"."))


def test_dispatch_sends_current_ai_studio_aq_auth_key(tmp_path):
    key="AQ."+"Z"*50
    s=settings(gemini_api_key=key)
    guard=g.Guard(tmp_path/"aq-quota.db",s)
    seen=[]
    def handler(req):
        seen.append(req.headers["x-goog-api-key"])
        return httpx.Response(200,json=response())
    ident,usage,value=g.dispatch(s,guard,body(),34816,client_factory=factory(handler))
    assert seen==[key]
    assert ident=="gemini-receipt" and value=={"ok":True}
