"""Offline Cloudinary adapter contract. No real credentials or external calls."""
from io import BytesIO
from types import SimpleNamespace
from uuid import uuid4
import hashlib,httpx,pytest
from app import media_storage as m
from app.cloudinary_storage import CloudinaryStorage
from app.a4_reports import report_key,valid_report_key

def settings(**kw):
    return SimpleNamespace(**{"media_storage_enabled":True,"media_storage_provider":"cloudinary",
        "cloudinary_cloud_name":"fixture","cloudinary_api_key":"fixture-key","cloudinary_api_secret":"fixture-secret",
        "cloudinary_erasure_approved":False,**kw})
def descriptor(mime="image/gif"):
    data=b"fixture-original-bytes";sha=hashlib.sha256(data).hexdigest()
    w,c,asset=uuid4(),uuid4(),uuid4()
    logical=report_key(w,c,asset,sha) if mime=="application/pdf" else m.object_key(w,c,sha,asset)
    return data,sha,m.storage_key(settings(),logical),w,c,asset

@pytest.mark.parametrize("mime,kind,fmt",[("image/jpeg","image","jpg"),("image/gif","image","gif"),("video/mp4","video","mp4"),("video/webm","video","webm"),("application/pdf","raw","pdf")])
def test_upload_original_read_and_range(mime,kind,fmt):
    data,sha,key,w,c,asset=descriptor(mime);public_id="safesphere/"+m.logical_key(key)
    head={"public_id":public_id,"asset_id":"f"*32,"resource_type":kind,"type":"authenticated",
        "bytes":len(data),"format":fmt,"context":{"custom":{"sha256":sha}}}
    state={"exists":False,"uploads":0}
    def handler(req):
        assert req.url.host=="api.cloudinary.com" and req.url.scheme=="https"
        assert req.url.path.startswith("/v1_1/fixture/")
        if "/resources/" in req.url.path:
            assert req.method=="GET" and req.headers["Authorization"].startswith("Basic ")
            return httpx.Response(200,json=head) if state["exists"] else httpx.Response(404)
        if req.url.path.endswith("/upload"):
            assert req.url.path.endswith(kind+"/upload")
            body=req.read()
            assert b'authenticated' in body and b'overwrite' in body and b'false' in body and data in body
            assert b'fixture-secret' not in body and b'signature' in body
            state["exists"]=True;state["uploads"]+=1
            return httpx.Response(200,json={"asset_id":"f"*32})
        assert req.url.path.endswith("/asset/download")
        params=dict(req.url.params);signature=params.pop("signature");params.pop("api_key")
        assert params["asset_id"]=="f"*32 and "format" not in params and "transformation" not in params
        assert signature==hashlib.sha256(("&".join(k+"="+v for k,v in sorted(params.items()))+"fixture-secret").encode()).hexdigest()
        return httpx.Response(200,headers={"Content-Type":mime},stream=httpx.ByteStream(data))
    store=CloudinaryStorage(settings(),client_factory=lambda:httpx.Client(transport=httpx.MockTransport(handler)))
    assert isinstance(m.PrivateStorage(settings()),CloudinaryStorage)
    store.put_verified(key,BytesIO(data),sha,len(data),mime)
    store.put_verified(key,BytesIO(data),sha,len(data),mime)
    assert state["uploads"]==1
    with store.open_verified(key,sha,len(data),mime) as stream:assert stream.read()==data
    stream=store.open_verified(key,sha,len(data),mime,(2,5))
    try:assert stream.read(2)+stream.read(20)==data[2:6] and stream.read()==b""
    finally:stream.close()
    if mime=="application/pdf":assert valid_report_key(key,w,c,asset,sha)
    else:assert m.valid_object_key(key,w,c,sha,asset)
    assert not m.key_matches_provider(settings(cloudinary_cloud_name="other"),key)
    with pytest.raises(m.StorageError):store.open_verified(m.logical_key(key),sha,len(data),mime)
    with pytest.raises(m.StorageError):store.delete_verified(key,sha,len(data),mime)

def test_corruption_denial_and_cross_provider_fail_closed():
    data,sha,key,w,c,asset=descriptor()
    public_id="safesphere/"+m.logical_key(key)
    head={"public_id":public_id,"asset_id":"f"*32,"resource_type":"image","type":"authenticated",
        "bytes":len(data),"format":"gif","context":{"custom":{"sha256":sha}}}
    def factory(status=200,**changes):
        def handler(req):
            if "/resources/" in req.url.path:return httpx.Response(200,json={**head,**changes})
            return httpx.Response(status,headers={"Content-Type":"image/gif"},stream=httpx.ByteStream(b"x"*len(data)))
        return lambda:httpx.Client(transport=httpx.MockTransport(handler))
    for client in (factory(),factory(302),factory(type="upload"),factory(access_control=[{"access_type":"anonymous"}])):
        store=CloudinaryStorage(settings(),client_factory=client)
        with pytest.raises(m.StorageError):store.open_verified(key,sha,len(data),"image/gif")
    store=CloudinaryStorage(settings(),client_factory=factory())
    with pytest.raises(m.StorageError):store.put_verified(key,BytesIO(b"bad"),sha,len(data),"image/gif")
    s3=m.PrivateStorage.__new__(m.PrivateStorage)
    with pytest.raises(m.StorageError):s3.open_verified(key,sha,len(data),"image/gif")
    assert not m.storage_configured(settings(cloudinary_api_secret=""))
    assert not m.valid_object_key(key,uuid4(),c,sha,asset)
