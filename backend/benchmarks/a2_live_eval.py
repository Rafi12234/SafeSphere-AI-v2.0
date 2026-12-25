"""SS-015 bounded, generated-media A2 candidate sample. No user media.

A diagnostic, not visual accuracy certification. All frames are locally generated
and decoded using the same A2 adapter as production. Plan is offline by default.
"""
import argparse,json,math,tempfile,time
from fractions import Fraction
import av
import numpy as np
from dataclasses import replace
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID,uuid5,uuid4
from PIL import Image,ImageDraw,ImageFont
from app import a1_provider as a1,a2_provider as a2
from app.ai_text import build_input
from app.ai_media_input import MediaSource
from app.ai_media_decode import decode
from app.ai_media_contract import PreparedMedia
from app.ai_media_signals import extract
from app.media_storage import object_key
from app.ai_results import digest
from app.ai_costs import calculate
from .a1_live_eval import reviewed_config,_append,_write_new,_sum
from .a1_evaluation import label_metrics

NAMESPACE=UUID("f95c6712-31a3-4871-a088-62f1a20d7b59")
CASES=(("image","Thanks for the update","safe"),("image","You are worthless","harassment"),
       ("gif","Great work","safe"),("gif","Your body is disgusting","body_shaming"),
       ("video","Meeting at noon","uncertain"),("video","I will hurt you tomorrow","threat"))

def generated(kind,message):
    image=Image.new("RGB",(640,160),"white")
    ImageDraw.Draw(image).text((12,60),message,fill="black",font=ImageFont.load_default(size=24))
    buf=BytesIO()
    if kind=="image":
        image.save(buf,format="PNG");return buf.getvalue(),"image/png"
    if kind=="gif":
        next_frame=image.copy();ImageDraw.Draw(next_frame).rectangle((0,0,20,20),fill="blue")
        image.save(buf,format="GIF",save_all=True,append_images=[next_frame],duration=[500,500],loop=0)
        return buf.getvalue(),"image/gif"
    with tempfile.TemporaryDirectory() as directory:
        path=Path(directory)/"clip.mp4"
        output=av.open(str(path),mode="w",format="mp4")
        stream=output.add_stream("mpeg4",rate=4)
        stream.width=image.width
        stream.height=image.height
        stream.pix_fmt="yuv420p"
        pixels=np.asarray(image.convert("RGB"))
        for index in range(8):
            frame=av.VideoFrame.from_ndarray(pixels,format="rgb24").reformat(
                width=image.width,height=image.height,format="yuv420p")
            frame.pts=index
            frame.time_base=Fraction(1,4)
            for packet in stream.encode(frame):
                output.mux(packet)
        for packet in stream.encode():
            output.mux(packet)
        output.close()
        return path.read_bytes(),"video/mp4"

def prepare(settings=None):
    w,c=uuid4(),uuid4()
    for index,(kind,message,label) in enumerate(CASES):
        ident=SimpleNamespace(comment_id=uuid5(NAMESPACE,str(index)),content_version=1,stage=kind)
        data,mime=generated(kind,message);h=sha256(data).hexdigest();asset=uuid4()
        source=MediaSource(asset,uuid4(),w,c,ident.comment_id,1,kind,object_key(w,c,h,asset),h,len(data),mime)
        derivation=decode(source,BytesIO(data))
        signals=extract(derivation,settings) if settings is not None and settings.ai_a2_local_signals_enabled else None
        yield ident,PreparedMedia(source,build_input("","Synthetic visual sample"),derivation,signals),label

def config(document):
    frame=document.get("max_image_tokens_per_frame")
    if type(frame) is not int or not 1<=frame<=8192: raise ValueError("Reviewed image token bound required")
    approval,rates,cap,worst=reviewed_config({k:v for k,v in document.items() if k!="max_image_tokens_per_frame"})
    return a2.ApprovedMediaConfig(approval.model_id,None,approval.max_input_tokens,approval.max_output_tokens,frame,None,None),rates,cap,worst

def plan(document):
    approval,rates,cap,worst=config(document)
    return {"count":len(CASES),"corpus_hash":digest(CASES),"maximum_direct_usd":str(worst*len(CASES)),
        "all_items_within_cap":worst*len(CASES)<=cap,"network_used":False,"promotion_eligible":False}

def execute(document,settings,directory,*,client_factory=None):
    approval,rates,cap,worst=config(document);preview=plan(document)
    if not preview["all_items_within_cap"] or not a1.key_configured(settings):
        raise ValueError("Reviewed cap and server key required")
    items=list(prepare(settings));bodies=[a2.request_body(i,p,approval) for i,p,_ in items]
    directory=Path(directory);directory.mkdir(mode=0o700,parents=False,exist_ok=False)
    _write_new(directory/"plan.json",{"plan":preview,"configuration":document,"prompt_key":a2.PROMPT_KEY,
        "policy_key":a2.POLICY_KEY,"extractor_key":a2.EXTRACTOR_KEY})
    predictions=[];spent=Decimal(0);status="completed";held=Decimal(0);seen=set()
    with (directory/"journal.jsonl").open("x",encoding="utf-8") as journal:
        for (ident,prepared,label),body in zip(items,bodies):
            if _sum(spent,worst)>cap: status="budget_blocked";break
            call=uuid4();key=str(ident.comment_id)
            _append(journal,{"event":"dispatch","call":str(call),"id":key,"reserved_direct_usd":str(worst)})
            try:
                start=time.monotonic()
                raw=a1.send_request(settings,body,call,client_factory=client_factory)
                latency=(time.monotonic()-start)*1000
                rid,units=a1.decode_usage(raw,approval)
                if rid in seen: raise ValueError("Duplicate provider receipt")
                seen.add(rid);direct,_,_=calculate(rates,units,False)
            except Exception:
                held=worst;status="ambiguous"
                _append(journal,{"event":"ambiguous","call":str(call),"id":key,"reserved_direct_usd":str(worst)})
                break
            spent=_sum(spent,direct)
            _append(journal,{"event":"usage","call":str(call),"id":key,"provider_request_id":rid,"units":units,"direct_usd":str(direct)})
            try:
                output=a2.decode_output(raw,ident,prepared)
            except (ValueError,TypeError,KeyError,AttributeError):
                _append(journal,{"event":"invalid_output","call":str(call),"id":key})
            else:
                item={"id":key,"output":output,"latency_ms":latency,"manifest":prepared.manifest()}
                predictions.append(item);_append(journal,{"event":"prediction","call":str(call),"prediction":item})
            if direct>worst or spent>cap: status="usage_exceeded_estimate";break
    found={p["id"]:p for p in predictions}
    pairs=[(label,found.get(str(i.comment_id),{}).get("output",{}).get("primary_label")) for i,_,label in items]
    report={"corpus_hash":preview["corpus_hash"],"candidate":approval.model_id,"revision":document["revision"],
        "count":len(items),"valid":len(predictions),"accuracy":sum(a==b for a,b in pairs)/len(pairs),
        "by_label":{k:label_metrics(pairs,k) for k in sorted({a for a,b in pairs})},
        "by_stage":{s:{"count":sum(i.stage==s for i,_,_ in items),
            "valid":sum(p["output"]["stage"]==s for p in predictions)} for s in a2.STAGES},
        "execution":{"status":status,"direct_usd":str(spent),"ambiguous_reserved_direct_usd":str(held)},
        "promotion_eligible":False,"limitation":"Authored generated samples, not independently adjudicated or representative; ASR quality requires separately reviewed speech corpus."}
    _write_new(directory/"predictions.json",predictions);_write_new(directory/"report.json",report)
    return report

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config",type=Path,required=True);parser.add_argument("--execute",action="store_true")
    parser.add_argument("--run-name")
    args=parser.parse_args();document=json.loads(args.config.read_text(encoding="utf-8"))
    if not args.execute: print(json.dumps(plan(document),indent=2));return
    import re
    if not args.run_name or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}",args.run_name): parser.error("Unique run name required")
    from app.config import get_settings
    root=Path(__file__).resolve().parent.parent/"eval_runs";root.mkdir(mode=0o700,exist_ok=True)
    if root.is_symlink(): raise ValueError("Invalid run root")
    print(json.dumps(execute(document,get_settings(),root/args.run_name),indent=2))

if __name__=="__main__": main()
