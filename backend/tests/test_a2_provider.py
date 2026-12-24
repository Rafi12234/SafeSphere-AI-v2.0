"""Generated images and mocked output only; no external model requests."""
from dataclasses import replace
from hashlib import sha256
from io import BytesIO
import json
from types import SimpleNamespace
from uuid import uuid4
import pytest
from PIL import Image
from app import a2_provider as a2
from app.ai_media_contract import PreparedMedia,MediaStageOutput,validate_media_output
from app.ai_media_decode import Frame,Derivation
from app.ai_media_input import MediaSource
from app.ai_text import build_input
from app.ai_results import digest
from app.media_storage import object_key

def fixture(kind="image"):
    buf=BytesIO();Image.new("RGB",(16,16),"blue").save(buf,format="JPEG")
    data=buf.getvalue();h=sha256(data).hexdigest()
    w,c,a,comment=uuid4(),uuid4(),uuid4(),uuid4()
    source=MediaSource(a,uuid4(),w,c,comment,1,kind,object_key(w,c,h,a),h,len(data),
        {"image":"image/jpeg","gif":"image/gif","video":"video/mp4"}[kind])
    derivation=Derivation(h,(Frame(0,0,h,data),),None,"partial" if kind=="video" else "complete",
        "fixture","absent" if kind=="video" else "not_applicable",None,digest("fixture"))
    prepared=PreparedMedia(source,build_input("untrusted comment","caption"),derivation)
    ident=SimpleNamespace(comment_id=comment,content_version=1,stage=kind)
    approved=a2.ApprovedMediaConfig("fixture",uuid4(),32768,1024,2048,uuid4(),uuid4())
    return ident,prepared,approved

def output(ident,**changes):
    return {"comment_id":str(ident.comment_id),"content_version":ident.content_version,"stage":ident.stage,
        "language":"unknown","primary_label":"safe","labels":["safe"],"severity":"none","explanation":"Fixture",
        "coverage":"complete","requires_review":False,"uncertainty":"low",
        "observations":[{"frame_index":0,"observation":"Blue square","visible_text":""}],**changes}

def test_visual_request_has_ordered_frames_no_storage_identifiers():
    ident,prepared,approved=fixture("gif")
    body=a2.request_body(ident,prepared,approved)
    assert body["store"] is False and body["tools"]==[] and body["text"]["format"]["strict"]
    content=body["input"][1]["content"]
    assert [i["type"] for i in content]==["input_text","input_text","input_image"]
    assert content[2]["image_url"].startswith("data:image/jpeg;base64,")
    raw=json.loads(content[0]["text"])
    assert raw["manifest"]["frames"]==[{"index":0,"timestamp_ms":0}]
    encoded=json.dumps(body)
    assert prepared.source.storage_key not in encoded and prepared.source.sha not in encoded
    assert str(prepared.source.asset_id) not in encoded
    assert "untrusted comment" not in body["input"][0]["content"]
    with pytest.raises(ValueError,match="token bound"):
        a2.request_body(ident,prepared,replace(approved,max_image_tokens_per_frame=32768))
    with pytest.raises(ValueError,match="Frame integrity"):
        a2.request_body(ident,replace(prepared,derivation=replace(prepared.derivation,
            frames=(replace(prepared.derivation.frames[0],jpeg=b"bad"),))),approved)

def test_visual_output_validation_and_partial_coverage():
    ident,prepared,_=fixture()
    assert validate_media_output(MediaStageOutput.model_validate(output(ident)),prepared)
    with pytest.raises(ValueError,match="unknown frame"):
        validate_media_output(MediaStageOutput.model_validate(output(ident,observations=[
            {"frame_index":5,"observation":"invented","visible_text":""}])),prepared)
    with pytest.raises(ValueError):
        MediaStageOutput.model_validate(output(ident,primary_label="harassment",labels=["harassment"],
            severity="medium",observations=[]))
    video,partial,_=fixture("video")
    with pytest.raises(ValueError,match="Partial input"):
        validate_media_output(MediaStageOutput.model_validate(output(video)),partial)
    accepted=MediaStageOutput.model_validate(output(video,primary_label="uncertain",labels=["uncertain"],
        severity="low",coverage="partial",requires_review=True))
    assert validate_media_output(accepted,partial)==accepted
    assert partial.manifest()["timestamp_kind"]=="nominal_sampling" and partial.manifest()["asr_status"]=="not_performed"

def test_response_exact_identity_and_refusal():
    ident,prepared,_=fixture()
    raw={"status":"completed","output":[{"type":"message","role":"assistant","status":"completed",
        "content":[{"type":"output_text","text":json.dumps(output(ident))}]}]}
    assert a2.decode_output(raw,ident,prepared)["primary_label"]=="safe"
    raw["output"][0]["content"][0]["text"]=json.dumps(output(ident,comment_id=str(uuid4())))
    with pytest.raises(ValueError,match="identity"):
        a2.decode_output(raw,ident,prepared)
    raw["output"][0]["content"]=[{"type":"refusal","refusal":"fixture"}]
    with pytest.raises(ValueError):
        a2.decode_output(raw,ident,prepared)
