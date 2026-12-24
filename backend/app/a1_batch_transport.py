"""Fixed-endpoint bounded OpenAI Batch API transport.

Verified against the official Batch / Files reference. No retries for POST,
no user-controlled URL, no raw input/output logs, short provider file expiry.
"""
import json,re
import httpx
from .a1_provider import _unique_json,request_body,decode_usage

ROOT="https://api.openai.com/v1"
MAX_INPUT=8*1024*1024
MAX_OUTPUT=32*1024*1024
TERMINAL={"completed","failed","expired","cancelled"}
PENDING={"validating","in_progress","finalizing","cancelling"}

def file_id(value):
    if not isinstance(value,str) or not re.fullmatch(r"file[-_][A-Za-z0-9_-]{1,200}",value):
        raise ValueError("Invalid provider file ID")
    return value

def batch_id(value):
    if not isinstance(value,str) or not re.fullmatch(r"batch_[A-Za-z0-9_-]{1,200}",value):
        raise ValueError("Invalid provider batch ID")
    return value

def jsonl(items,approval):
    if not 2<=len(items)<=100 or len({str(rid) for _,_,rid in items})!=len(items):
        raise ValueError("Batch item bound or duplicate")
    body=b"".join((json.dumps({"custom_id":str(rid),"method":"POST","url":"/v1/responses",
        "body":request_body(ident,prepared,approval)},ensure_ascii=False,separators=(",",":"))+"\n").encode()
        for ident,prepared,rid in items)
    if len(body)>MAX_INPUT:
        raise ValueError("Batch input bound")
    return body

def parse_files(blobs,expected):
    found={}
    for blob in blobs:
        if len(blob)>MAX_OUTPUT:
            raise ValueError("Batch output bound")
        for line in blob.splitlines():
            if not line.strip():
                continue
            if len(line)>262144:
                raise ValueError("Batch output line bound")
            row=json.loads(line,object_pairs_hook=_unique_json)
            if not isinstance(row,dict) or row.get("custom_id") not in expected:
                raise ValueError("Unexpected batch output identity")
            key=row["custom_id"]
            if key in found:
                found[key]=None  # Duplicate means no trustworthy per-item receipt.
            else:
                found[key]=row
    return found

def usage_for(body,approval):
    # The separately approved Batch price is authoritative. A missing online
    # service tier is permitted only in a verified Batch response envelope.
    if not isinstance(body,dict) or body.get("service_tier") not in (None,"default"):
        raise ValueError("Unexpected batch response tier")
    return decode_usage({**body,"service_tier":"default"},approval)

class Transport:
    def __init__(self,settings,client_factory=None):
        self.settings=settings
        self.factory=client_factory or (lambda:httpx.Client(timeout=httpx.Timeout(65,connect=5),
            follow_redirects=False,trust_env=False))

    def _request(self,method,path,*,limit=262144,allow_missing=False,**kwargs):
        with self.factory() as client:
            with client.stream(method,ROOT+path,headers={"Authorization":"Bearer "+self.settings.ai_openai_api_key},**kwargs) as response:
                if response.status_code==404 and allow_missing:
                    return None
                if response.status_code not in (200,201):
                    raise ValueError("Provider batch request unconfirmed")
                raw=bytearray()
                for chunk in response.iter_bytes():
                    if len(raw)+len(chunk)>limit:
                        raise ValueError("Provider batch response bound")
                    raw.extend(chunk)
                return bytes(raw)

    def _json(self,method,path,**kwargs):
        raw=self._request(method,path,**kwargs)
        return json.loads(raw,object_pairs_hook=_unique_json) if raw is not None else None

    def upload(self,group,body):
        if not 0<len(body)<=MAX_INPUT:
            raise ValueError("Batch input bound")
        raw=self._json("POST","/files",data={"purpose":"batch","expires_after[anchor]":"created_at",
            "expires_after[seconds]":"172800"},files={"file":("safesphere-"+str(group)+".jsonl",body,"application/jsonl")})
        if raw.get("purpose")!="batch" or raw.get("bytes")!=len(body):
            raise ValueError("Provider file identity mismatch")
        return file_id(raw.get("id"))

    def create(self,group,input_id):
        raw=self._json("POST","/batches",json={"input_file_id":file_id(input_id),"endpoint":"/v1/responses",
            "completion_window":"24h","metadata":{"safesphere_group":str(group)},
            "output_expires_after":{"anchor":"created_at","seconds":86400}})
        return self.verify(raw,group,input_id)

    def verify(self,raw,group,input_id,expected_batch=None):
        if not isinstance(raw,dict) or raw.get("input_file_id")!=file_id(input_id) or raw.get("endpoint")!="/v1/responses" or (raw.get("metadata") or {}).get("safesphere_group")!=str(group):
            raise ValueError("Remote batch scope mismatch")
        ident=batch_id(raw.get("id"))
        if expected_batch and expected_batch!=ident:
            raise ValueError("Remote batch identity changed")
        if raw.get("status") not in PENDING|TERMINAL:
            raise ValueError("Unknown remote status")
        for key in ("output_file_id","error_file_id"):
            if raw.get(key) is not None:
                file_id(raw[key])
        return raw

    def retrieve(self,group,input_id,ident):
        return self.verify(self._json("GET","/batches/"+batch_id(ident)),group,input_id,ident)

    def cancel(self,group,input_id,ident):
        return self.verify(self._json("POST","/batches/"+batch_id(ident)+"/cancel"),group,input_id,ident)

    def content(self,ident):
        return self._request("GET","/files/"+file_id(ident)+"/content",limit=MAX_OUTPUT)

    def delete(self,ident):
        raw=self._json("DELETE","/files/"+file_id(ident),allow_missing=True)
        return raw is None or (raw.get("id")==ident and raw.get("deleted") is True)
