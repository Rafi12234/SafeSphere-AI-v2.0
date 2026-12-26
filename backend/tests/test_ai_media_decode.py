"""Generated local media only; no provider, network, or real content."""
from io import BytesIO
from hashlib import sha256
from uuid import uuid4
import shutil
import subprocess
import pytest
from PIL import Image
from app.ai_media_input import MediaSource
from app.ai_media_decode import decode,DecoderUnavailable
from app.media_storage import object_key,StorageError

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

@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"),reason="FFmpeg/FFprobe system dependency")
def test_video_sampling_and_audio(tmp_path):
    path=tmp_path/"sample.mp4"
    ffmpeg=shutil.which("ffmpeg")
    subprocess.run([ffmpeg,"-v","error","-f","lavfi","-i","color=c=blue:s=64x64:r=8",
        "-f","lavfi","-i","sine=frequency=440:sample_rate=16000","-t","3","-c:v","libx264",
        "-threads","1","-c:a","aac",str(path)],check=True,timeout=20)
    data=path.read_bytes()
    out=decode(source("video","video/mp4",data),BytesIO(data))
    assert out.coverage=="partial" and 1<=len(out.frames)<=16
    assert out.audio_status=="extracted" and out.audio_wav.startswith(b"RIFF")



def test_video_without_ffmpeg_is_a_clear_nonretryable_prerequisite(monkeypatch):
    monkeypatch.setattr("app.ai_media_decode.shutil.which",lambda name:None)
    data=b"not-decoded-because-prerequisite-is-checked-first"
    with pytest.raises(DecoderUnavailable,match="FFmpeg and FFprobe"):
        decode(source("video","video/mp4",data),BytesIO(data))
