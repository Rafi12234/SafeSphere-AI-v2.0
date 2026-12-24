"""Authenticated Cloudinary original-object adapter, no public delivery URLs.

Uses fixed HTTPS REST endpoints, signed uploads/downloads, no transformations,
no redirects, private temporary files and full-byte integrity checks. No
credentials, provider URLs or response bodies are exposed to application logs.
"""
import hashlib,json,re,tempfile,time
from urllib.parse import quote
import httpx
from .media_storage import StorageError,cloud_configured,storage_namespace,logical_key

MIMES={"image/jpeg":("image","jpg",10_000_000),"image/png":("image","png",10_000_000),
    "image/webp":("image","webp",10_000_000),"image/gif":("image","gif",10_000_000),
    "video/mp4":("video","mp4",100_000_000),"video/webm":("video","webm",100_000_000),
    "application/pdf":("raw","pdf",10_000_000)}
UUID_PATTERN=r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
LOGICAL=re.compile(r"workspaces/"+UUID_PATTERN+r"/connections/"+UUID_PATTERN+
    r"/(?:media/(?P<media>[0-9a-f]{64})/"+UUID_PATTERN+r"|reports/"+UUID_PATTERN+r"/(?P<report>[0-9a-f]{64})\.pdf)")
MAX_JSON=262144
READ_SECONDS=120

def _unique(pairs):
    d={}
    for k,v in pairs:
        if k in d:raise ValueError("Duplicate JSON field")
        d[k]=v
    return d

class _Slice:
    def __init__(self,file,start,length):
        self.file=file;self.remaining=length;file.seek(start)
    def read(self,n=-1):
        if n is None or n<0:n=self.remaining
        data=self.file.read(min(n,self.remaining));self.remaining-=len(data)
        return data
    def close(self):self.file.close()

class CloudinaryStorage:
    def __init__(self,settings,*,client_factory=None):
        if not cloud_configured(settings):raise StorageError("Cloudinary storage is not configured")
        self.namespace=storage_namespace(settings)
        self.root="https://api.cloudinary.com/v1_1/"+settings.cloudinary_cloud_name+"/"
        self.api_key=settings.cloudinary_api_key
        self.secret=settings.cloudinary_api_secret
        self.erasure_approved=getattr(settings,"cloudinary_erasure_approved",False)
        self.factory=client_factory or (lambda:httpx.Client(timeout=httpx.Timeout(30,connect=5,write=60),
            follow_redirects=False,trust_env=False))
    def _descriptor(self,key,sha,size,mime):
        if not isinstance(key,str) or not key.startswith(self.namespace):raise StorageError("Storage provider mismatch")
        logical=logical_key(key);match=LOGICAL.fullmatch(logical or "")
        if not match or not re.fullmatch(r"[0-9a-f]{64}",sha or "") or sha!=(match.group("media") or match.group("report")):
            raise StorageError("Invalid Cloudinary object descriptor")
        if mime not in MIMES or type(size) is not int:raise StorageError("Invalid Cloudinary media type or size")
        kind,fmt,limit=MIMES[mime]
        if not 0<size<=limit or (kind=="raw")!=bool(match.group("report")):
            raise StorageError("Cloudinary object exceeds supported size or type")
        # Generation UUID and hash are part of the public ID, not author IDs.
        return kind,fmt,"safesphere/"+logical
    def _signed(self,params):
        p={**params,"timestamp":str(int(time.time()))}
        raw="&".join(k+"="+str(v) for k,v in sorted(p.items()))+self.secret
        return {**p,"signature":hashlib.sha256(raw.encode()).hexdigest(),"api_key":self.api_key}
    def _json(self,client,method,path,*,missing=False,**kwargs):
        try:
            with client.stream(method,self.root+path,**kwargs) as response:
                if missing and response.status_code==404:return None
                if response.status_code!=200:raise StorageError("Cloudinary request unavailable")
                buf=bytearray()
                for chunk in response.iter_bytes():
                    if len(buf)+len(chunk)>MAX_JSON:raise StorageError("Cloudinary response exceeds bound")
                    buf.extend(chunk)
            data=json.loads(buf,object_pairs_hook=_unique)
            if not isinstance(data,dict) or "error" in data:raise StorageError("Cloudinary response invalid")
            return data
        except (httpx.HTTPError,ValueError,OSError) as exc:
            raise StorageError("Cloudinary request unavailable") from None
    def _head(self,client,kind,public_id):
        return self._json(client,"GET",kind_path(kind,public_id),missing=True,
            auth=(self.api_key,self.secret),params={"context":"true"})
    @staticmethod
    def _asset(head,kind,fmt,public_id,sha,size):
        if not isinstance(head,dict):raise StorageError("Cloudinary asset unavailable")
        aid=head.get("asset_id")
        context=head.get("context") or {}
        if not isinstance(context,dict) or not isinstance(context.get("custom"),dict):
            raise StorageError("Cloudinary integrity metadata missing")
        if (head.get("public_id")!=public_id or head.get("resource_type")!=kind or head.get("type")!="authenticated"
            or head.get("bytes")!=size or context["custom"].get("sha256")!=sha
            or (kind!="raw" and head.get("format")!=fmt)
            or not isinstance(aid,str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,128}",aid)
            or head.get("access_control")):
            raise StorageError("Cloudinary asset integrity metadata mismatch")
        return aid
    def _download(self,client,aid,sha,size,mime):
        # Asset-ID download returns original bytes when format/transformation
        # are omitted. It uses the authenticated API, not a CDN URL.
        params=self._signed({"asset_id":aid,"expires_at":str(int(time.time())+180)})
        tmp=tempfile.TemporaryFile(mode="w+b")
        try:
            start=time.monotonic();count=0;h=hashlib.sha256()
            with client.stream("GET",self.root+"asset/download",params=params,headers={"Accept-Encoding":"identity"}) as response:
                content=response.headers.get("Content-Type","").split(";",1)[0].lower()
                length=response.headers.get("Content-Length")
                if (response.status_code!=200 or response.headers.get("Content-Encoding","identity")!="identity"
                    or content not in (mime,"application/octet-stream") or (length is not None and length!=str(size))):
                    raise StorageError("Cloudinary original download rejected")
                for chunk in response.iter_raw():
                    count+=len(chunk)
                    if count>size or time.monotonic()-start>READ_SECONDS:raise StorageError("Cloudinary download exceeds bound")
                    h.update(chunk);tmp.write(chunk)
            if count!=size or h.hexdigest()!=sha:raise StorageError("Cloudinary original byte integrity mismatch")
            tmp.seek(0);return tmp
        except BaseException as exc:
            tmp.close()
            if isinstance(exc,(httpx.HTTPError,OSError,ValueError)):raise StorageError("Cloudinary download unavailable") from None
            raise
    @staticmethod
    def _verify_source(source,sha,size):
        h=hashlib.sha256();count=0
        try:
            source.seek(0)
            while chunk:=source.read(65536):
                count+=len(chunk)
                if count>size:raise StorageError("Cloudinary upload size mismatch")
                h.update(chunk)
            if count!=size or h.hexdigest()!=sha:raise StorageError("Cloudinary upload integrity mismatch")
            source.seek(0)
        except (OSError,ValueError):raise StorageError("Cloudinary upload source unavailable") from None
    def put_verified(self,key,source,sha,size,mime):
        kind,fmt,public_id=self._descriptor(key,sha,size,mime)
        self._verify_source(source,sha,size)
        try:
            with self.factory() as client:
                head=self._head(client,kind,public_id)
                if head is None:
                    params=self._signed({"public_id":public_id,"type":"authenticated","overwrite":"false",
                        "backup":"false","discard_original_filename":"true","context":"sha256="+sha})
                    # Explicit signed type; no remote URL/preset/transformation.
                    self._json(client,"POST",kind+"/upload",data=params,files={"file":("asset."+fmt,source,mime)})
                    head=self._head(client,kind,public_id)
                aid=self._asset(head,kind,fmt,public_id,sha,size)
                with self._download(client,aid,sha,size,mime):pass
        except (httpx.HTTPError,OSError,ValueError):raise StorageError("Cloudinary upload unavailable") from None
    def open_verified(self,key,sha,size,mime,selection=None):
        kind,fmt,public_id=self._descriptor(key,sha,size,mime)
        if selection is not None:
            if (not isinstance(selection,tuple) or len(selection)!=2 or any(type(x) is not int for x in selection)
                or not 0<=selection[0]<=selection[1]<size):raise StorageError("Invalid media range")
        try:
            with self.factory() as client:
                head=self._head(client,kind,public_id)
                aid=self._asset(head,kind,fmt,public_id,sha,size)
                tmp=self._download(client,aid,sha,size,mime)
            if selection is not None:return _Slice(tmp,selection[0],selection[1]-selection[0]+1)
            return tmp
        except (httpx.HTTPError,OSError,ValueError):raise StorageError("Cloudinary read unavailable") from None
    def delete_verified(self,key,sha,size,mime):
        kind,fmt,public_id=self._descriptor(key,sha,size,mime)
        # This is an explicit operator-reviewed lifecycle gate. Cloudinary
        # backups/CDN retention are external and are not inferred from a 404.
        if not self.erasure_approved:raise StorageError("Cloudinary erasure requires operator review")
        try:
            with self.factory() as client:
                head=self._head(client,kind,public_id)
                # Unknown prior deletion is ambiguous; never infer erasure.
                aid=self._asset(head,kind,fmt,public_id,sha,size)
                with self._download(client,aid,sha,size,mime):pass
                result=self._json(client,"POST",kind+"/destroy",data=self._signed({"asset_id":aid,"invalidate":"true"}))
                if result.get("result")!="ok" or self._head(client,kind,public_id) is not None:
                    raise StorageError("Cloudinary deletion could not be verified")
        except (httpx.HTTPError,OSError,ValueError):raise StorageError("Cloudinary deletion unavailable") from None

def kind_path(kind,public_id):
    return "resources/"+kind+"/authenticated/"+quote(public_id,safe="")
