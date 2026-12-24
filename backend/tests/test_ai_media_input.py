from dataclasses import replace
from hashlib import sha256
from io import BytesIO
from unittest.mock import Mock
from uuid import uuid4
import pytest
from app.ai_media_input import MediaSource,verified_bytes
from app.media_storage import object_key,StorageError

def fixture():
    data=b"GIF89a"+b"synthetic bytes only"
    w,c,a=uuid4(),uuid4(),uuid4()
    digest=sha256(data).hexdigest()
    source=MediaSource(a,uuid4(),w,c,uuid4(),1,"gif",object_key(w,c,digest,a),digest,len(data),"image/gif")
    return source,data

def test_verified_media_reads_full_hash_and_closes_private_stream():
    source,data=fixture()
    store=Mock()
    body=BytesIO(data)
    store.open_verified.return_value=body
    with verified_bytes(store,source) as stream:
        assert stream.read()==data
    assert body.closed and stream.closed
    store.open_verified.assert_called_once_with(source.storage_key,source.sha,source.size,source.mime)

@pytest.mark.parametrize("change",["scope","size","kind","mime","generation"])
def test_invalid_descriptor_never_reads_storage(change):
    source,_=fixture()
    bad={"scope":{"workspace_id":uuid4()},"size":{"size":2**40},"kind":{"kind":"text"},
         "mime":{"mime":"text/html"},"generation":{"asset_id":uuid4()}}[change]
    store=Mock()
    with pytest.raises(StorageError):
        with verified_bytes(store,replace(source,**bad)):
            pytest.fail("unexpected media")
    store.open_verified.assert_not_called()

@pytest.mark.parametrize("variant",["short","long","tampered","wrong_magic"])
def test_stream_integrity_fails_closed(variant):
    source,data=fixture()
    if variant=="wrong_magic":
        data=b"HTML!!"+data[6:]
        digest=sha256(data).hexdigest()
        source=replace(source,sha=digest,storage_key=object_key(source.workspace_id,source.connection_id,digest,source.asset_id))
    else:
        data={"short":data[:-1],"long":data+b"x","tampered":data[:-1]+b"!"}[variant]
    store=Mock()
    body=BytesIO(data)
    store.open_verified.return_value=body
    with pytest.raises(StorageError):
        with verified_bytes(store,source):
            pytest.fail("unverified bytes")
    assert body.closed
