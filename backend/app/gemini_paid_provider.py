"""Explicit paid Gemini A1/A2 transport. No implicit consent, keys or retry."""
import json
from types import SimpleNamespace
import httpx
from . import gemini_demo_transport as g
from .provider_projection import project

PROVIDER="gemini_paid"

def key(settings):
    # Separate reviewed billed credential from the free diagnostics list.
    keys=g.keys(SimpleNamespace(gemini_api_key=settings.gemini_paid_api_key))
    if len(keys)!=1:raise ValueError("Exactly one billing-enabled Gemini key required")
    return keys[0]

def enabled(settings):
    try:
        return bool(settings.ai_real_provider==PROVIDER and settings.gemini_paid_project_confirmed
            and not settings.gemini_demo_enabled and bool(key(settings))
            and settings.ai_a1_microbatch_size==1 and not settings.ai_a1_async_batch_size
            and not settings.ai_a1_async_batch_transfer_approved and not settings.ai_a1_escalation_enabled)
    except (ValueError,AttributeError):
        return False

def run(settings,body,approval,*,client_factory=None):
    if not enabled(settings) or approval.provider!=PROVIDER or body["model"]!=approval.model_id:
        raise ValueError("Paid Gemini route disabled")
    if not g.MODEL.fullmatch(approval.model_id) or not g.MODEL.fullmatch(approval.revision):
        raise ValueError("Reviewed Gemini model and exact version required")
    projected,restore=project(body)
    payload=g.request(projected)
    factory=client_factory or (lambda:httpx.Client(timeout=httpx.Timeout(120,connect=5),follow_redirects=False,trust_env=False))
    with factory() as client:
        with client.stream("POST",g.ROOT+approval.model_id+":generateContent",json=payload,
                           headers={"x-goog-api-key":key(settings)}) as response:
            if response.status_code!=200:
                raise ValueError("Gemini dispatch unconfirmed")
            buf=bytearray()
            for chunk in response.iter_bytes():
                if len(buf)+len(chunk)>g.MAX_RESPONSE:
                    raise ValueError("Gemini response too large")
                buf.extend(chunk)
    ident,usage,value=g.decode(json.loads(buf,object_pairs_hook=g.unique),approval.revision)
    units={"input_tokens":usage["input_tokens"],"cached_input_tokens":usage["cached_input_tokens"],
           "output_tokens":usage["output_tokens"]+usage["reasoning_tokens"]}
    if units["input_tokens"]+units["cached_input_tokens"]>approval.max_input_tokens or units["output_tokens"]>approval.max_output_tokens:
        raise ValueError("Actual usage exceeds reviewed bounds")
    try:
        value=restore(value)
    except (ValueError,TypeError,KeyError,AttributeError):
        value=None
    return ident,units,value
