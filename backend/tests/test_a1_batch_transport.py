"""Offline Batch API transport and exact custom-ID reconciliation contracts."""
from types import SimpleNamespace
from uuid import uuid4
import json
import httpx,pytest
from app import a1_provider as a1
from app.a1_batch_transport import Transport,jsonl,parse_files,usage_for
from app.ai_text import build_input
from test_a1_provider import response

def test_batch_http_and_exact_scope():
    group=uuid4();ids=[uuid4(),uuid4()]
    approval=a1.ApprovedConfig("fixture",uuid4(),32768,1024,uuid4(),uuid4())
    prepared=build_input("Synthetic text")
    items=[(SimpleNamespace(comment_id=uuid4(),content_version=1),prepared,rid) for rid in ids]
    body=jsonl(items,approval);rows=[json.loads(line) for line in body.splitlines()]
    assert [r["custom_id"] for r in rows]==[str(x) for x in ids]
    assert all(r["body"]["store"] is False and r["url"]=="/v1/responses" for r in rows)
    remote={"id":"batch_fixture","input_file_id":"file-fixture","endpoint":"/v1/responses",
        "metadata":{"safesphere_group":str(group)},"status":"completed","output_file_id":"file-output","error_file_id":None}
    calls=[]
    def handler(request):
        calls.append((request.method,request.url.path))
        assert request.url.host=="api.openai.com"
        if request.url.path=="/v1/files" and request.method=="POST":
            assert b"expires_after[seconds]" in request.content and body in request.content
            return httpx.Response(200,json={"id":"file-fixture","purpose":"batch","bytes":len(body)})
        if request.url.path=="/v1/batches" and request.method=="POST":
            assert json.loads(request.content)["completion_window"]=="24h"
            return httpx.Response(200,json=remote)
        if request.url.path=="/v1/batches/batch_fixture":
            return httpx.Response(200,json=remote)
        if request.url.path=="/v1/files/file-output/content":
            return httpx.Response(200,content=json.dumps({"custom_id":str(ids[1]),"response":None,"error":{"code":"batch_expired"}}).encode())
        if request.method=="DELETE":
            return httpx.Response(200,json={"id":"file-fixture","deleted":True})
        raise AssertionError("Unexpected request")
    t=Transport(SimpleNamespace(ai_openai_api_key="fixture-key"),lambda:httpx.Client(transport=httpx.MockTransport(handler)))
    assert t.upload(group,body)=="file-fixture"
    assert t.create(group,"file-fixture")==remote
    assert t.retrieve(group,"file-fixture","batch_fixture")==remote
    assert str(ids[1]) in parse_files([t.content("file-output")],{str(i) for i in ids})
    assert t.delete("file-fixture")
    with pytest.raises(ValueError):
        t.retrieve(uuid4(),"file-fixture","batch_fixture")
    with pytest.raises(ValueError):
        t.content("../secrets")
    line=json.dumps({"custom_id":str(ids[0])}).encode()
    assert parse_files([line,line],{str(ids[0])})[str(ids[0])] is None
    with pytest.raises(ValueError):
        parse_files([line],{str(ids[1])})
    raw=response(items[0][0],"fixture");raw.pop("service_tier")
    assert usage_for(raw,approval)[1]["input_tokens"]==80
