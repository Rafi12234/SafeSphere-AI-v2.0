"""Optional loopback-only inference adapter for real authorized Page data.

Requires a trusted, network-isolated Ollama server, local model blobs and an
evaluated immutable digest. No cloud models, arbitrary URLs, downloads, tools,
API key, external retries, or fake external usage receipts.
"""
import json,re
import httpx
from .provider_projection import project
from .gemini_demo_transport import unique

PROVIDER="ollama_local"
ROOT="http://127.0.0.1:11434/api/"
MAX_RESPONSE=262144
MODEL=re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,100}:[A-Za-z0-9][A-Za-z0-9._-]{0,100}")
DIGEST=re.compile(r"[a-f0-9]{64}")
def selected(settings):
    return getattr(settings,"ai_real_provider","openai")
def enabled(settings):
    return bool(selected(settings)==PROVIDER and settings.ai_local_inference_enabled and settings.ai_local_inference_isolated
        and settings.ai_a1_microbatch_size==1 and not settings.ai_a1_async_batch_size
        and not settings.ai_a1_async_batch_transfer_approved and not settings.ai_a1_escalation_enabled)
def model_ok(model,revision):
    return bool(isinstance(model,str) and MODEL.fullmatch(model) and "cloud" not in model.lower()
        and isinstance(revision,str) and DIGEST.fullmatch(revision))
def price_ok(provider,model,revision,rates,markup):
    if provider=="openai":return True
    if provider=="gemini_free":
        from .gemini_demo_transport import MODEL
        return bool(MODEL.fullmatch(model) and MODEL.fullmatch(revision) and not markup and all(v==0 for v in rates.values()))
    if provider=="gemini_paid":
        from .gemini_demo_transport import MODEL
        return bool(MODEL.fullmatch(model) and MODEL.fullmatch(revision))
    return bool(provider==PROVIDER and model_ok(model,revision) and not markup and all(v==0 for v in rates.values()))
def _read(client,method,endpoint,**kwargs):
    with client.stream(method,ROOT+endpoint,**kwargs) as response:
        if response.status_code!=200:raise ValueError("Local inference unavailable")
        buf=bytearray()
        for chunk in response.iter_bytes():
            if len(buf)+len(chunk)>MAX_RESPONSE:raise ValueError("Local response exceeds bound")
            buf.extend(chunk)
    return json.loads(buf,object_pairs_hook=unique)
def verify_model(client,model,revision):
    if not model_ok(model,revision):raise ValueError("Invalid reviewed local model")
    tags=_read(client,"GET","tags")
    rows=tags.get("models",[])
    matches=[m for m in rows if isinstance(m,dict) and m.get("name")==model and m.get("model")==model]
    if len(matches)!=1 or matches[0].get("digest")!=revision or matches[0].get("remote_model") or matches[0].get("remote_host"):
        raise ValueError("Local model digest or identity mismatch")
def body_for(body,approval):
    projected,restore=project(body)
    messages=projected["input"]
    if projected.get("tools")!=[] or [m["role"] for m in messages]!=["system","user"] or not isinstance(messages[0]["content"],str):
        raise ValueError("Unsupported local inference request")
    content=messages[1]["content"];images=[]
    if isinstance(content,str):value=content
    else:
        lines=[]
        for p in content:
            if p["type"]=="input_text":lines.append(p["text"])
            elif p["type"]=="input_image" and p["image_url"].startswith("data:image/jpeg;base64,"):
                images.append(p["image_url"].split(",",1)[1]);lines.append("[Image "+str(len(images))+" corresponds to the preceding frame label]")
            else:raise ValueError("Unsupported local media")
        value="\n".join(lines)
    user={"role":"user","content":value}
    if images:user["images"]=images
    payload={"model":approval.model_id,"messages":[{"role":"system","content":messages[0]["content"]},user],
        "format":projected["text"]["format"]["schema"],"stream":False,"think":False,
        "options":{"num_ctx":approval.max_input_tokens+approval.max_output_tokens,"num_predict":approval.max_output_tokens,"temperature":0}}
    if len(json.dumps(payload,ensure_ascii=False).encode())>12*1024*1024:raise ValueError("Local request exceeds bound")
    return payload,restore
def run(settings,body,approval,reservation,*,client_factory=None):
    if not enabled(settings) or approval.provider!=PROVIDER or body["model"]!=approval.model_id:
        raise ValueError("Local inference is disabled")
    payload,restore=body_for(body,approval)
    factory=client_factory or (lambda:httpx.Client(timeout=httpx.Timeout(120,connect=5),follow_redirects=False,trust_env=False))
    with factory() as client:
        verify_model(client,approval.model_id,approval.revision)
        raw=_read(client,"POST","chat",json=payload)
        verify_model(client,approval.model_id,approval.revision)
    if raw.get("model")!=approval.model_id or raw.get("done") is not True:raise ValueError("Unconfirmed local inference")
    p,c=raw.get("prompt_eval_count"),raw.get("eval_count")
    k=raw.get("prompt_eval_cached_count",0)
    if any(type(x) is not int or x<0 for x in (p,c,k)) or k>p:raise ValueError("Local token counts unavailable")
    units={"input_tokens":p-k,"cached_input_tokens":k,"output_tokens":c}
    value=None;message=raw.get("message") or {}
    if raw.get("done_reason")=="stop" and p<=approval.max_input_tokens and c<=approval.max_output_tokens and message.get("role")=="assistant" and not message.get("tool_calls"):
        try:
            content=message["content"]
            if isinstance(content,str) and len(content.encode())<=32768:value=restore(json.loads(content,object_pairs_hook=unique))
        except (ValueError,TypeError,KeyError,AttributeError):pass
    # The local receipt is the durable SafeSphere reservation identity, NOT
    # an external provider request ID or vendor invoice. Token counts are
    # measured by the local server; cost rates must be registered as zero.
    return "local_"+str(reservation),units,value
