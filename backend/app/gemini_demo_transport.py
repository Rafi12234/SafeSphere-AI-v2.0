"""Gemini unpaid synthetic evaluation transport; never wired to real Page data.

One project quota shared by all credentials. No quota hopping, automatic retry
after an uncertain dispatch, external files or user-selected endpoints.
"""
import json,re,sqlite3,time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
from uuid import uuid4
import httpx

ROOT="https://generativelanguage.googleapis.com/v1beta/models/"
MAX_RESPONSE=262144
MAX_REQUEST=12*1024*1024
MODEL=re.compile(r"gemini-[a-z0-9][a-z0-9.-]{0,100}")
# Google AI Studio supports both legacy API keys and newer AQ. auth keys.
# AQ. keys are 53 characters total: the prefix plus 50 URL-safe characters.
KEY=re.compile(r"[A-Za-z0-9_-]{20,256}")
AUTH_KEY=re.compile(r"AQ\.[A-Za-z0-9_-]{50}")
PROJECT_ID=re.compile(r"[a-z][a-z0-9-]{4,28}[a-z0-9]")
class Blocked(ValueError):pass
class Ambiguous(Blocked):pass
class Quota(Blocked):pass

def valid_key(value):
    return bool(KEY.fullmatch(value) or AUTH_KEY.fullmatch(value))

def keys(s):
    raw=s.gemini_api_key
    if not raw.strip():return ()
    values=tuple(dict.fromkeys(x.strip() for x in raw.split(",")))
    if len(values)>100 or any(not valid_key(x) or x.upper().startswith(("YOUR_","REPLACE_","PLACEHOLDER","CHANGEME")) for x in values):
        raise Blocked("Invalid Gemini credential list")
    return values

def project_keyring(s):
    """Pair each API key with its independently quota-scoped Google project ID."""
    values=keys(s)
    if not values:
        return ()
    raw=getattr(s,"gemini_project_ids","").strip()
    if not raw:
        if len(values)==1:
            return (("single-project",values[0]),)
        raise Blocked("GEMINI_PROJECT_IDS must map one distinct project ID to every Gemini API key")
    project_ids=tuple(x.strip() for x in raw.split(","))
    if len(project_ids)!=len(values) or any(not PROJECT_ID.fullmatch(x) for x in project_ids):
        raise Blocked("GEMINI_PROJECT_IDS must contain one valid project ID per Gemini API key")
    if len(set(project_ids))!=len(project_ids):
        raise Blocked("Each Gemini API key must map to a distinct project ID")
    return tuple(zip(project_ids,values))

def configured(s):
    return bool(s.gemini_demo_enabled and s.gemini_free_project_confirmed and keys(s)
        and MODEL.fullmatch(s.gemini_model) and (MODEL.fullmatch(s.gemini_expected_model_version)
            or (getattr(s,"safesphere_profile","advanced")=="hackathon" and not s.gemini_expected_model_version))
        and s.gemini_demo_rpm>0 and s.gemini_demo_rpd>0 and s.gemini_demo_tpm>0)

def unique(pairs):
    result={}
    for k,v in pairs:
        if k in result:raise ValueError("Duplicate response field")
        result[k]=v
    return result

def request(body):
    # Translate only the existing known system/user and structured schema
    # shape; reject tools, external URLs and unfamiliar input types.
    if body.get("tools")!=[] or body.get("store") is not False or body.get("stream") is not False:
        raise Blocked("Unsupported demo request")
    messages=body["input"]
    if len(messages)!=2 or [m["role"] for m in messages]!=["system","user"] or not isinstance(messages[0]["content"],str):
        raise Blocked("Unsupported message layout")
    content=messages[1]["content"]
    if isinstance(content,str):parts=[{"text":content}]
    else:
        parts=[]
        for p in content:
            if p.get("type")=="input_text":parts.append({"text":p["text"]})
            elif p.get("type")=="input_image" and p["image_url"].startswith("data:image/jpeg;base64,"):
                parts.append({"inlineData":{"mimeType":"image/jpeg","data":p["image_url"].split(",",1)[1]}})
            else:raise Blocked("Unsupported demo media")
    out={"systemInstruction":{"parts":[{"text":messages[0]["content"]}]},
         "contents":[{"role":"user","parts":parts}],
         "generationConfig":{"candidateCount":1,"maxOutputTokens":body["max_output_tokens"],
              "responseMimeType":"application/json","responseJsonSchema":body["text"]["format"]["schema"]}}
    if len(json.dumps(out,ensure_ascii=False).encode())>MAX_REQUEST:raise Blocked("Demo request too large")
    return out

def decode(raw,expected):
    # No synthetic OpenAI receipt. Preserve Gemini's own response identity and
    # token counters, including thinking tokens separately.
    version=raw.get("modelVersion") if isinstance(raw,dict) else None
    if not isinstance(version,str) or not MODEL.fullmatch(version) or (expected and version!=expected):
        raise Ambiguous("Gemini model identity mismatch")
    ident=raw.get("responseId")
    if not isinstance(ident,str) or not 1<=len(ident)<=256:raise Ambiguous("Missing Gemini response identity")
    u=raw.get("usageMetadata")
    if not isinstance(u,dict):raise Ambiguous("Missing Gemini usage")
    names=("promptTokenCount","candidatesTokenCount","thoughtsTokenCount","cachedContentTokenCount","totalTokenCount")
    p,c,t,k,total=[u.get(n,0) for n in names]
    if any(type(x) is not int or x<0 for x in (p,c,t,k,total)) or "promptTokenCount" not in u or "totalTokenCount" not in u or k>p or total!=p+c+t or u.get("toolUsePromptTokenCount",0):
        raise Ambiguous("Unsupported Gemini usage")
    usage={"input_tokens":p-k,"cached_input_tokens":k,"output_tokens":c,"reasoning_tokens":t}
    candidates=raw.get("candidates",[])
    if not isinstance(candidates,list):raise Ambiguous("Invalid candidates")
    # Safety refusals and truncation are recorded as terminal no-result, not
    # retried with alternate credentials or treated as harmless content.
    if len(candidates)!=1 or candidates[0].get("finishReason")!="STOP":
        return ident,usage,None
    parts=candidates[0].get("content",{}).get("parts",[])
    outputs=[]
    for part in parts:
        if part.get("thought") is True:continue
        if not isinstance(part.get("text"),str) or "functionCall" in part:return ident,usage,None
        outputs.append(part["text"])
    if len(outputs)!=1 or len(outputs[0].encode())>32768:return ident,usage,None
    try:value=json.loads(outputs[0],object_pairs_hook=unique)
    except (ValueError,TypeError):value=None
    return ident,usage,value

class Guard:
    """Local single-host evaluation journal; do not use across hosts.

    All keys/models share conservative rolling RPM/TPM and Pacific day RPD.
    Attempt state is durable before dispatch. A crash leaves a blocked latch.
    """
    def __init__(self,path,s):
        self.path=Path(path);self.path.parent.mkdir(parents=True,exist_ok=True)
        self.s=s
        with self.db() as db:
            db.execute("CREATE TABLE IF NOT EXISTS attempts(id TEXT PRIMARY KEY, at REAL NOT NULL, day TEXT NOT NULL, tokens INTEGER NOT NULL, state TEXT NOT NULL, cooldown REAL NOT NULL DEFAULT 0)")
            db.execute("CREATE INDEX IF NOT EXISTS attempts_at ON attempts(at)")
    def db(self):
        db=sqlite3.connect(self.path,timeout=10,isolation_level=None)
        db.execute("PRAGMA busy_timeout=10000")
        return db
    def claim(self,tokens,now=None):
        now=time.time() if now is None else now
        day=datetime.fromtimestamp(now,ZoneInfo("America/Los_Angeles")).date().isoformat()
        db=self.db()
        try:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM attempts WHERE state IN ('submitted','ambiguous') LIMIT 1").fetchone():raise Ambiguous("Earlier dispatch requires manual reconciliation")
            if db.execute("SELECT 1 FROM attempts WHERE cooldown>? LIMIT 1",(now,)).fetchone():raise Quota("Shared provider cooldown active")
            n,t=db.execute("SELECT count(*),coalesce(sum(tokens),0) FROM attempts WHERE at>?",(now-60,)).fetchone()
            daily=db.execute("SELECT count(*) FROM attempts WHERE day=?",(day,)).fetchone()[0]
            if n>=self.s.gemini_demo_rpm or daily>=self.s.gemini_demo_rpd or t+tokens>self.s.gemini_demo_tpm:raise Quota("Shared demo quota reached")
            ident=uuid4().hex
            db.execute("INSERT INTO attempts(id,at,day,tokens,state) VALUES(?,?,?,?,'submitted')",(ident,now,day,tokens))
            db.execute("COMMIT")
            return ident
        finally:db.close()
    def finish(self,ident,state,cooldown=0):
        if state not in ("completed","rejected","quota","ambiguous"):raise ValueError("Invalid attempt state")
        with self.db() as db:
            n=db.execute("UPDATE attempts SET state=?,cooldown=? WHERE id=? AND state='submitted'",(state,cooldown,ident)).rowcount
            if n!=1:raise Ambiguous("Attempt journal fence changed")

def explicitly_invalid_key(raw):
    # Only a structured API_KEY_INVALID rejection authorizes credential
    # replacement. A project denial, 429, timeout or 5xx never switches keys.
    if not isinstance(raw,dict):return False
    err=raw.get("error",{})
    return isinstance(err,dict) and any(isinstance(d,dict) and d.get("@type")=="type.googleapis.com/google.rpc.ErrorInfo"
        and d.get("reason")=="API_KEY_INVALID" and d.get("domain")=="googleapis.com" for d in err.get("details",[]))

def dispatch(s,guard,body,token_bound,*,client_factory=None,version_observer=None):
    if not configured(s):raise Blocked("Gemini synthetic demo not configured")
    if body["model"]!=s.gemini_model or type(token_bound) is not int or token_bound<=0:raise Blocked("Invalid approved demo bound")
    payload=request(body)
    factory=client_factory or (lambda:httpx.Client(timeout=httpx.Timeout(65,connect=5),follow_redirects=False,trust_env=False))
    for key in keys(s):
        attempt=guard.claim(token_bound)
        try:
            with factory() as client:
                with client.stream("POST",ROOT+s.gemini_model+":generateContent",json=payload,headers={"x-goog-api-key":key}) as response:
                    status=response.status_code
                    retry=response.headers.get("Retry-After","")
                    buf=bytearray()
                    for chunk in response.iter_bytes():
                        if len(buf)+len(chunk)>MAX_RESPONSE:raise Ambiguous("Provider response too large")
                        buf.extend(chunk)
            if status==429:
                delay=max(60,int(retry)) if retry.isascii() and retry.isdigit() and len(retry)<=8 else 60
                guard.finish(attempt,"quota",time.time()+delay)
                raise Quota("Provider quota reached; all keys paused")
            try:raw=json.loads(buf,object_pairs_hook=unique)
            except (ValueError,TypeError):raise Ambiguous("Unconfirmed Gemini response") from None
            if status==400 and explicitly_invalid_key(raw):
                guard.finish(attempt,"rejected")
                continue
            if status in (400,401,403,404):
                guard.finish(attempt,"rejected")
                raise Blocked("Provider rejected demo request")
            if status!=200:raise Ambiguous("Unconfirmed Gemini dispatch")
            receipt=decode(raw,s.gemini_expected_model_version)
            if sum(receipt[1].values())>token_bound:raise Ambiguous("Provider usage exceeded reviewed bound")
            guard.finish(attempt,"completed")
            if version_observer is not None:version_observer(raw["modelVersion"])
            return receipt
        except (Quota,Blocked) as exc:
            if isinstance(exc,Ambiguous):guard.finish(attempt,"ambiguous")
            raise
        except Exception:
            guard.finish(attempt,"ambiguous")
            raise Ambiguous("Unconfirmed Gemini dispatch; no automatic retry") from None
    raise Blocked("Configured credentials explicitly rejected")
