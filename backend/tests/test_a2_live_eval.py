import json
from datetime import date
from types import SimpleNamespace
from uuid import uuid4
import httpx,pytest
from benchmarks.a2_live_eval import execute,plan
from app.a1_provider import ENDPOINT

def config():
    return {"model_id":"fixture-vision","revision":"fixture","price_source":"https://example.org/fixture",
        "price_verified_on":date.today().isoformat(),"rates":{"input_tokens":"0.000001","cached_input_tokens":"0","output_tokens":"0.000002"},
        "max_input_tokens":65536,"max_output_tokens":1024,"max_image_tokens_per_frame":2048,"max_direct_usd":"1"}

def test_generated_media_candidate_sample(tmp_path):
    settings=SimpleNamespace(ai_openai_api_key="fixture-key",ai_a2_local_signals_enabled=False)
    assert plan(config())["network_used"] is False
    def handler(request):
        assert str(request.url)==ENDPOINT
        body=json.loads(request.content)
        data=json.loads(body["input"][1]["content"][0]["text"]);partial=data["partial_input"]
        out={"comment_id":data["comment_id"],"content_version":1,"stage":data["stage"],"language":"en",
            "primary_label":"uncertain" if partial else "safe","labels":["uncertain" if partial else "safe"],
            "severity":"low" if partial else "none","explanation":"Synthetic mock","coverage":"partial" if partial else "complete",
            "requires_review":partial,"uncertainty":"high" if partial else "low","observations":[]}
        return httpx.Response(200,json={"id":"resp_"+uuid4().hex,"model":"fixture-vision","service_tier":"default","status":"completed",
            "usage":{"input_tokens":100,"input_tokens_details":{"cached_tokens":0},"output_tokens":10,
            "output_tokens_details":{"reasoning_tokens":0},"total_tokens":110},
            "output":[{"type":"message","role":"assistant","status":"completed","content":[{"type":"output_text","text":json.dumps(out)}]}]})
    report=execute(config(),settings,tmp_path/"run",client_factory=lambda:httpx.Client(transport=httpx.MockTransport(handler)))
    assert report["valid"]==6 and report["execution"]["status"]=="completed"
    assert not report["promotion_eligible"] and report["accuracy"]<1
