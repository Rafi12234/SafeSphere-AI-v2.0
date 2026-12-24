from io import BytesIO
from unittest.mock import Mock
import pytest
from app.stored_media import parse_range
from app.media_storage import PrivateStorage,StorageError

@pytest.mark.parametrize("value,expected",[(None,None),("bytes=0-4",(0,4)),("bytes=5-",(5,9)),
    ("bytes=-3",(7,9)),("bytes=1-99",(1,9)),("bytes=-99",(0,9))])
def test_range(value,expected):
    assert parse_range(value,10)==expected

@pytest.mark.parametrize("value",["bytes=10-","bytes=4-3","bytes=-0","bytes=0-1,4-5","items=0-2","bytes= 0-2"])
def test_invalid_range(value):
    with pytest.raises(ValueError):
        parse_range(value,10)

def test_object_response_is_verified_and_invalid_stream_closed():
    obj=PrivateStorage.__new__(PrivateStorage)
    obj.bucket="private-ci"
    obj.client=Mock()
    body=BytesIO(b"12")
    data={"Body":body,"ContentLength":2,"ContentType":"video/mp4","Metadata":{"sha256":"a"*64},
          "ContentRange":"bytes 1-2/8","ResponseMetadata":{"HTTPStatusCode":206}}
    obj.client.get_object.return_value=data
    assert obj.open_verified("key","a"*64,8,"video/mp4",(1,2)) is body
    assert obj.client.get_object.call_args.kwargs["Range"]=="bytes=1-2"
    obj.client.get_object.return_value={**data,"ContentRange":"bytes 2-3/8"}
    with pytest.raises(StorageError):
        obj.open_verified("key","a"*64,8,"video/mp4",(1,2))
    assert body.closed
