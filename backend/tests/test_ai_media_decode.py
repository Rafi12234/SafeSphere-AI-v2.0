"""Generated local media only; no provider, network, or real content."""
from fractions import Fraction
from io import BytesIO
from hashlib import sha256
from uuid import uuid4
import sys
import pytest
import av
import numpy as np
from PIL import Image
from app.ai_media_input import MediaSource
from app.ai_media_decode import decode
from app.media_storage import object_key,StorageError

pytestmark=pytest.mark.skipif(sys.platform not in ("linux","win32"),reason="Supported local decoder platforms")


def source(kind,mime,data):
    w,c,a=uuid4(),uuid4(),uuid4()
    h=sha256(data).hexdigest()
    return MediaSource(a,uuid4(),w,c,uuid4(),1,kind,object_key(w,c,h,a),h,len(data),mime)


def test_image_and_gif_decode():
    still=Image.new("RGBA",(24,24),(255,0,0,128))
    buffer=BytesIO();still.save(buffer,format="PNG")
    data=buffer.getvalue()
    out=decode(source("image","image/png",data),BytesIO(data))
    assert out.coverage=="complete" and len(out.frames)==1 and out.audio_status=="not_applicable"
    gif=BytesIO()
    still.convert("RGB").save(gif,format="GIF",save_all=True,append_images=[Image.new("RGB",(24,24),"blue")],
        duration=[120,250],loop=0,disposal=2)
    data=gif.getvalue()
    out=decode(source("gif","image/gif",data),BytesIO(data))
    assert out.coverage=="complete" and [f.timestamp_ms for f in out.frames]==[0,120]
    assert out.duration_ms==370 and out.frames[0].sha256_hex!=out.frames[1].sha256_hex


def test_gif_caps_and_corrupt_file():
    frames=[Image.new("RGB",(16,16),(i*10,0,0)) for i in range(20)]
    gif=BytesIO();frames[0].save(gif,format="GIF",save_all=True,append_images=frames[1:],duration=100,loop=0)
    data=gif.getvalue()
    out=decode(source("gif","image/gif",data),BytesIO(data))
    assert out.coverage=="partial" and len(out.frames)==16 and out.frames[-1].index==19
    bad=b"GIF89a"+b"broken"
    with pytest.raises(StorageError):
        decode(source("gif","image/gif",bad),BytesIO(bad))


def _make_video(path):
    output=av.open(str(path),mode="w",format="mp4")
    video=output.add_stream("mpeg4",rate=8)
    video.width=64
    video.height=64
    video.pix_fmt="yuv420p"
    audio=output.add_stream("aac",rate=16000)
    audio.layout="mono"
    for index in range(24):
        pixels=np.zeros((64,64,3),dtype=np.uint8)
        pixels[:,:,2]=index*8
        frame=av.VideoFrame.from_ndarray(pixels,format="rgb24").reformat(width=64,height=64,format="yuv420p")
        frame.pts=index
        frame.time_base=Fraction(1,8)
        for packet in video.encode(frame):
            output.mux(packet)
    # 48 AAC frames = 3.072 seconds of bounded mono audio.
    for start in range(0,48*1024,1024):
        samples=np.zeros((1,1024),dtype=np.float32)
        frame=av.AudioFrame.from_ndarray(samples,format="fltp",layout="mono")
        frame.sample_rate=16000
        frame.pts=start
        frame.time_base=Fraction(1,16000)
        for packet in audio.encode(frame):
            output.mux(packet)
    for packet in video.encode():
        output.mux(packet)
    for packet in audio.encode():
        output.mux(packet)
    output.close()


def test_video_sampling_and_audio(tmp_path):
    path=tmp_path/"sample.mp4"
    _make_video(path)
    data=path.read_bytes()
    out=decode(source("video","video/mp4",data),BytesIO(data))
    assert out.coverage=="partial" and 1<=len(out.frames)<=16
    assert out.audio_status=="extracted" and out.audio_wav.startswith(b"RIFF")
