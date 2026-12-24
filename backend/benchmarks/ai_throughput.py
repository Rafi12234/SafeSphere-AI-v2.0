"""SS-049 offline adapter/decoder throughput and explicit cost scenario.

Synthetic fixture usage and latency are not measured provider behavior.
Runs actual bounded request/response validators and offline media decoding
with mock HTTP. No database, real key, network, or production data required.
The G2 DB benchmark measures persisted barriers separately. This harness does
not replace full real-worker throughput or candidate quality benchmarks.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal,localcontext
from hashlib import sha256
from io import BytesIO
import json,math,platform,os,time
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4
import httpx
from PIL import Image
from app import a1_provider as a1,a2_provider as a2
from app.ai_text import build_input
from app.ai_media_input import MediaSource
from app.ai_media_decode import decode
from app.ai_media_contract import PreparedMedia
from app.ai_costs import calculate,quantities
from app.media_storage import object_key

STAGES=("text","image","gif","video")
# Synthetic request usage (not model estimates or a measured tokenizer).
UNITS={"text":{"input_tokens":800,"cached_input_tokens":0,"output_tokens":150},
       "image":{"input_tokens":1800,"cached_input_tokens":0,"output_tokens":200},
       "gif":{"input_tokens":6500,"cached_input_tokens":0,"output_tokens":250},
       "video":{"input_tokens":12000,"cached_input_tokens":0,"output_tokens":300}}
MIX={"text":88,"image":8,"gif":3,"video":1}
SCOPE=(uuid4(),uuid4())
def p95(values):
    return round(sorted(values)[math.ceil(.95*len(values))-1],3) if values else None

def fixture(kind):
    # Generate PNG/GIF bytes in process; the video branch uses an explicitly
    # provided generated MP4 fixture (never a URL or production file).
    if kind=="video":
        return None
    buf=BytesIO();im=Image.new("RGB",(64,64),"blue")
    if kind=="image":
        im.save(buf,format="PNG")
    else:
        im.save(buf,format="GIF",save_all=True,append_images=[Image.new("RGB",(64,64),"red")],
            duration=[120,250],loop=0,disposal=2)
    return buf.getvalue()

def build(kind,index,video_bytes):
    comment=uuid4();identity=SimpleNamespace(comment_id=comment,content_version=1,stage=kind)
    context=build_input("Synthetic comment বাংলা "+str(index),"Synthetic caption")
    if kind=="text":
        config=a1.ApprovedConfig("mock-text",None,32768,1024,None,None)
        return identity,context,config,a1
    data=video_bytes if kind=="video" else fixture(kind)
    h=sha256(data).hexdigest();w,c=SCOPE;asset=uuid4()
    source=MediaSource(asset,uuid4(),w,c,comment,1,kind,object_key(w,c,h,asset),h,len(data),
        {"image":"image/png","gif":"image/gif","video":"video/mp4"}[kind])
    prepared=PreparedMedia(source,context,decode(source,BytesIO(data)))
    config=a2.ApprovedMediaConfig("mock-"+kind,None,131072,1024,2048,None,None)
    return identity,prepared,config,a2

def one(kind,index,video_bytes,delay_ms):
    start=time.perf_counter()
    identity,prepared,approval,adapter=build(kind,index,video_bytes)
    body=adapter.request_body(identity,prepared,approval)
    prep_ms=(time.perf_counter()-start)*1000
    partial=kind=="video" or (kind!="text" and prepared.partial)
    payload={"comment_id":str(identity.comment_id),"content_version":1,"stage":kind,"language":"unknown",
        "primary_label":"uncertain" if partial else "safe","labels":["uncertain"] if partial else ["safe"],
        "severity":"low" if partial else "none","explanation":"Synthetic contract fixture, not a model finding",
        "coverage":"partial" if partial else "complete","requires_review":partial,"uncertainty":"high" if partial else "low"}
    if kind=="text":
        payload.update(target_type="none",speech_context="neutral",context_required=False,evidence_spans=[])
    else:
        payload["observations"]=[{"frame_index":prepared.derivation.frames[0].index,"observation":"Generated fixture","visible_text":""}]
    units=UNITS[kind]
    def handler(request):
        if delay_ms:
            time.sleep(delay_ms/1000)
        assert str(request.url)==a1.ENDPOINT and request.headers["authorization"]=="Bearer mock-benchmark-key"
        return httpx.Response(200,json={"id":"resp_"+uuid4().hex,"model":approval.model_id,"service_tier":"default",
            "status":"completed","usage":{"input_tokens":units["input_tokens"]+units["cached_input_tokens"],
              "input_tokens_details":{"cached_tokens":units["cached_input_tokens"]},"output_tokens":units["output_tokens"],
              "output_tokens_details":{"reasoning_tokens":0},"total_tokens":sum(units.values())},
            "output":[{"type":"message","role":"assistant","status":"completed","content":[{"type":"output_text","text":json.dumps(payload)}]}]})
    raw=a1.send_request(SimpleNamespace(ai_openai_api_key="mock-benchmark-key"),body,uuid4(),
        client_factory=lambda:httpx.Client(transport=httpx.MockTransport(handler)))
    _,actual=a1.decode_usage(raw,approval)
    decoded=adapter.decode_output(raw,identity,prepared)
    assert decoded["coverage"]==payload["coverage"] and actual==units
    return {"stage":kind,"prep_ms":prep_ms,"wall_ms":(time.perf_counter()-start)*1000,"units":actual,
            "partial":partial}

def scenario(rates,counts=None):
    counts=counts or {"text":880000,"image":80000,"gif":30000,"video":10000}
    if set(counts)!=set(STAGES) or any(type(v) is not int or v<0 for v in counts.values()):
        raise ValueError("Explicit nonnegative modality counts required")
    result={}
    total=Decimal(0)
    with localcontext() as ctx:
        ctx.prec=80
        for stage,n in counts.items():
            cfg=rates[stage]
            if type(cfg["markup_eligible"]) is not bool:
                raise ValueError("Explicit markup eligibility required")
            # Rates must be supplied externally. No default guessed prices.
            quantities(cfg["rates"])
            units={k:v*n for k,v in UNITS[stage].items()}
            direct,markup,charge=calculate(cfg["rates"],units,cfg["markup_eligible"])
            result[stage]={"comments":n,"synthetic_units":units,"direct_usd":str(direct),"markup_usd":str(markup),"total_usd":str(charge)}
            total+=charge
    return {"kind":"scenario_using_synthetic_units_not_provider_estimate","counts":counts,"by_stage":result,"total_usd":str(total)}

def run(video_bytes,*,pages=2,workers=4,delay_ms=5):
    if not 1<=pages<=10 or not 1<=workers<=8 or not 0<=delay_ms<=1000:
        raise ValueError("Invalid bounded benchmark configuration")
    if not video_bytes or len(video_bytes)>4*1024*1024:
        raise ValueError("Generated MP4 fixture required")
    reports=[];all_results=[]
    for page in range(pages):
        start=time.perf_counter()
        # Independent bounded pools; joining every pool is the simulated
        # page barrier. The following page is not constructed until then.
        with ThreadPoolExecutor(max_workers=len(STAGES)) as pools:
            def pool(stage):
                with ThreadPoolExecutor(max_workers=workers) as tasks:
                    begin=time.perf_counter()
                    results=list(tasks.map(lambda i:one(stage,page*100+i,video_bytes,delay_ms),range(MIX[stage])))
                    return stage,results,(time.perf_counter()-begin)*1000
            results=list(pools.map(pool,STAGES))
        rows=[r for _,items,_ in results for r in items]
        assert len(rows)==100
        wall=(time.perf_counter()-start)*1000
        reports.append({"page":page+1,"members":len(rows),"wall_ms":round(wall,3),
            "slowest_pool":max(results,key=lambda x:x[2])[0],
            "pools":{stage:{"requests":len(items),"wall_ms":round(ms,3),
                "request_p95_ms":p95([r["wall_ms"] for r in items]),
                "prep_p95_ms":p95([r["prep_ms"] for r in items])} for stage,items,ms in results}})
        all_results.extend(rows)
    wall=sum(p["wall_ms"] for p in reports)
    return {"kind":"offline_mock_http_and_local_decoder","environment":{"python":platform.python_version(),"platform":platform.platform(),"cpus":os.cpu_count()},
        "pages":reports,"workers_per_pool":workers,"injected_http_delay_ms":delay_ms,"requests":len(all_results),
        "partial":sum(r["partial"] for r in all_results),"members_per_second":round(len(all_results)/(wall/1000),3),
        "page_p95_ms":p95([p["wall_ms"] for p in reports]),"synthetic_unit_profile":UNITS,
        "million_comment_projection":{"pages":10000,"hours_at_same_mock_page_mean":round((wall/pages)*10000/3600000,4)},
        "limitations":["No provider call or actual token measurements","No database I/O in this harness","No mixed-comment fusion or batch quality measurement","Video remains sampled/partial","Projection is not SLA or production cost"]}

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--video-fixture",type=Path,required=True)
    parser.add_argument("--output",type=Path,required=True)
    parser.add_argument("--pages",type=int,default=2)
    parser.add_argument("--workers",type=int,default=4)
    parser.add_argument("--delay-ms",type=int,default=5)
    parser.add_argument("--rates",type=Path)
    args=parser.parse_args()
    if args.video_fixture.stat().st_size>4*1024*1024:
        parser.error("Fixture exceeds bound")
    result=run(args.video_fixture.read_bytes(),pages=args.pages,workers=args.workers,delay_ms=args.delay_ms)
    if args.rates:
        result["cost_scenario"]=scenario(json.loads(args.rates.read_text(encoding="utf-8")))
    args.output.write_text(json.dumps(result,indent=2,allow_nan=False)+"\n",encoding="utf-8")
    print("AI_THROUGHPUT "+json.dumps(result,allow_nan=False))

if __name__=="__main__":
    main()
