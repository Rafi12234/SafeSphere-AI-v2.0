import json
from datetime import datetime,timezone
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4
import httpx
import pytest
from benchmarks.a1_live_eval import plan,execute
from benchmarks.a1_seed_corpus import corpus

def config(**changes):
    return {"model_id":"fixture-model","revision":"fixture-v1","price_source":"https://example.org/fixture-price",
            "price_verified_on":datetime.now(timezone.utc).date().isoformat(),
            "rates":{"input_tokens":"0.000001","cached_input_tokens":"0.0000001","output_tokens":"0.000002"},
            "max_input_tokens":32768,"max_output_tokens":1024,"max_direct_usd":"1",**changes}

def mock_success(request):
    body=json.loads(request.content)
    data=json.loads(body["input"][1]["content"])
    output={"comment_id":data["comment_id"],"content_version":1,"stage":"text","language":"unknown",
        "primary_label":"uncertain","labels":["uncertain"],"severity":"low","explanation":"Synthetic test fixture",
        "coverage":"complete","requires_review":True,"target_type":"unknown","speech_context":"unknown",
        "uncertainty":"high","context_required":False,"evidence_spans":[]}
    return httpx.Response(200,json={"id":"resp_"+uuid4().hex,"model":"fixture-model","service_tier":"default",
        "status":"completed","usage":{"input_tokens":100,"input_tokens_details":{"cached_tokens":0},
        "output_tokens":20,"output_tokens_details":{"reasoning_tokens":0},"total_tokens":120},
        "output":[{"type":"message","role":"assistant","status":"completed",
          "content":[{"type":"output_text","text":json.dumps(output)}]}]})

def test_plan_is_offline_and_cap_conservative():
    result=plan(config(),corpus(),"dev")
    assert not result["network_used"] and result["all_items_within_cap"]
    assert result["count"]==10 and not result["promotion_eligible"]
    assert not plan(config(max_direct_usd="0.000001"),corpus(),"dev")["all_items_within_cap"]
    with pytest.raises(ValueError):
        plan(config(price_verified_on="2000-01-01"),corpus(),"dev")

def test_explicit_run_records_actual_cost_without_promotion(tmp_path):
    settings=SimpleNamespace(ai_openai_api_key="fixture-key")
    factory=lambda:httpx.Client(transport=httpx.MockTransport(mock_success))
    directory=tmp_path/"run"
    report=execute(config(),settings,directory,client_factory=factory)
    assert report["execution"]["status"]=="completed" and report["valid"]==10
    assert Decimal(report["execution"]["direct_usd"])==Decimal("0.0014")
    assert not report["promotion_eligible"]
    journal=[json.loads(line) for line in (directory/"journal.jsonl").read_text().splitlines()]
    assert len(journal)==30 and journal[0]["event"]=="dispatch"
    assert "fixture-key" not in (directory/"journal.jsonl").read_text()
    with pytest.raises(FileExistsError):
        execute(config(),settings,directory,client_factory=factory)

def test_ambiguous_request_stops_without_retry(tmp_path):
    calls=[]
    def timeout(request):
        calls.append(1)
        raise httpx.ReadTimeout("fixture",request=request)
    report=execute(config(),SimpleNamespace(ai_openai_api_key="fixture-key"),tmp_path/"ambiguous",
                   client_factory=lambda:httpx.Client(transport=httpx.MockTransport(timeout)))
    assert report["execution"]["status"]=="ambiguous" and len(calls)==1
    assert Decimal(report["execution"]["ambiguous_reserved_direct_usd"])>0
    assert report["missing"]==10
    with pytest.raises(ValueError,match="cap"):
        execute(config(max_direct_usd="0.00001"),SimpleNamespace(ai_openai_api_key="fixture-key"),
                tmp_path/"blocked",client_factory=lambda:httpx.Client(transport=httpx.MockTransport(timeout)))
    assert len(calls)==1 and not (tmp_path/"blocked").exists()


def test_batch_candidate_path_preserves_per_item_and_actual_usage(tmp_path):
    calls=[]
    def handler(request):
        body=json.loads(request.content);data=json.loads(body["input"][1]["content"])
        items=data.get("items",[data]);calls.append(len(items))
        outputs=[{"comment_id":i["comment_id"],"content_version":1,"stage":"text","language":"unknown",
            "primary_label":"uncertain","labels":["uncertain"],"severity":"low","explanation":"Fixture",
            "coverage":"complete","requires_review":True,"target_type":"unknown","speech_context":"unknown",
            "uncertainty":"high","context_required":False,"evidence_spans":[]} for i in items]
        payload={"items":outputs} if "items" in data else outputs[0]
        return httpx.Response(200,json={"id":"resp_"+uuid4().hex,"model":"fixture-model","service_tier":"default",
            "status":"completed","usage":{"input_tokens":100,"input_tokens_details":{"cached_tokens":0},
            "output_tokens":20,"output_tokens_details":{"reasoning_tokens":0},"total_tokens":120},
            "output":[{"type":"message","role":"assistant","status":"completed","content":[{"type":"output_text","text":json.dumps(payload)}]}]})
    preview=plan(config(),corpus(),"dev",batch_size=4)
    report=execute(config(),SimpleNamespace(ai_openai_api_key="fixture-key"),tmp_path/"batch",
        batch_size=4,client_factory=lambda:httpx.Client(transport=httpx.MockTransport(handler)))
    assert sum(calls)==10 and len(calls)==preview["request_count"]<10
    assert report["valid"]==10 and report["execution"]["request_count"]==len(calls)
    assert Decimal(report["execution"]["direct_usd"])==Decimal("0.00014")*len(calls)
    assert report["provenance"]["adapter_version"].endswith("batch-4")
