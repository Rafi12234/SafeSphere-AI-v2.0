"""SS-019 bounded offline media derivation. No classification or paid calls."""
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import signal
import shutil
import subprocess
import sys
import tempfile
import wave
from .ai_media_input import prepare_media_source,current_source,valid_source
from .media_storage import StorageError
from .ai_results import digest

DECODER_VERSION="ss019-pillow13-ffmpeg-portable-v2"


class DecoderUnavailable(StorageError):
    """A required local decoder executable is missing; retrying cannot help."""


MAX_FRAMES=16
MAX_FRAME_BYTES=512_000
MAX_AUDIO_BYTES=1_000_000

@dataclass(frozen=True)
class Frame:
    index:int
    timestamp_ms:int|None
    sha256_hex:str
    jpeg:bytes

@dataclass(frozen=True)
class Derivation:
    source_sha:str
    frames:tuple[Frame,...]
    duration_ms:int|None
    coverage:str
    reason:str
    audio_status:str
    audio_wav:bytes|None
    input_hash:str

def _read(path,limit):
    if path.is_symlink() or not path.is_file() or not 0<path.stat().st_size<=limit:
        raise StorageError("Invalid decoder output")
    return path.read_bytes()

def decode(source,stream):
    if not valid_source(source):
        raise StorageError("Unsupported decoder source")
    if source.kind=="video" and (not shutil.which("ffmpeg") or not shutil.which("ffprobe")):
        raise DecoderUnavailable("FFmpeg and FFprobe must be installed and available on PATH for video analysis")
    with tempfile.TemporaryDirectory(prefix="safesphere-a2-") as name:
        root=Path(name)
        hasher=hashlib.sha256()
        remaining=source.size
        with (root/"input").open("wb") as dst:
            while remaining:
                chunk=stream.read(min(65536,remaining))
                if not chunk or len(chunk)>remaining:
                    raise StorageError("Incomplete decoder input")
                dst.write(chunk);hasher.update(chunk);remaining-=len(chunk)
        if stream.read(1) or hasher.hexdigest()!=source.sha:
            raise StorageError("Decoder input integrity mismatch")
        env={"PATH":os.environ.get("PATH",""),"HOME":str(root),"LANG":"C.UTF-8",
             "TMP":str(root),"TEMP":str(root),"TMPDIR":str(root)}
        if os.name=="nt":
            for name in ("SYSTEMROOT","WINDIR","PATHEXT"):
                if os.environ.get(name):
                    env[name]=os.environ[name]
        command=[sys.executable,"-I",str(Path(__file__).with_name("media_decoder_child.py")),
                 source.kind,source.mime]
        options={"cwd":root,"env":env,"stdin":subprocess.DEVNULL,
                 "stdout":subprocess.DEVNULL,"stderr":subprocess.DEVNULL}
        if os.name=="nt":
            options["creationflags"]=getattr(subprocess,"CREATE_NEW_PROCESS_GROUP",0)
        else:
            options["start_new_session"]=True
        try:
            proc=subprocess.Popen(command,**options)
        except OSError:
            raise StorageError("Media decoder could not start") from None
        try:
            if proc.wait(timeout=65)!=0:
                raise StorageError("Media decoder rejected input")
        except subprocess.TimeoutExpired:
            if os.name=="nt":
                taskkill=shutil.which("taskkill")
                if taskkill:
                    try:
                        subprocess.run([taskkill,"/F","/T","/PID",str(proc.pid)],
                            stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                            check=False,timeout=5)
                    except (OSError,subprocess.TimeoutExpired):
                        pass
                if proc.poll() is None:
                    proc.kill()
            else:
                try:
                    os.killpg(proc.pid,signal.SIGKILL)
                except ProcessLookupError:
                    pass
            proc.wait()
            raise StorageError("Media decoder deadline exceeded") from None
        try:
            manifest=json.loads(_read(root/"manifest.json",16384))
            items=manifest["frames"]
            if not isinstance(items,list) or not 1<=len(items)<=MAX_FRAMES:
                raise ValueError("frame count")
            frames=[]
            last=-1
            last_time=-1
            for i,item in enumerate(items):
                index,stamp=item["index"],item["timestamp_ms"]
                if type(index) is not int or not last<index<64:
                    raise ValueError("frame order")
                if stamp is not None:
                    if type(stamp) is not int or stamp<last_time or stamp<0:
                        raise ValueError("frame time")
                    last_time=stamp
                last=index
                jpeg=_read(root/f"frame-{i:03d}.jpg",MAX_FRAME_BYTES)
                if not jpeg.startswith(b"\xff\xd8\xff") or not jpeg.endswith(b"\xff\xd9"):
                    raise ValueError("jpeg")
                frames.append(Frame(index,stamp,hashlib.sha256(jpeg).hexdigest(),jpeg))
            coverage=manifest["coverage"]
            reason=manifest["reason"]
            audio_status=manifest["audio"]
            duration=manifest["duration_ms"]
            if coverage not in ("complete","partial") or not isinstance(reason,str) or len(reason)>100:
                raise ValueError("coverage")
            if source.kind=="video" and coverage!="partial":
                raise ValueError("sampled video cannot be complete")
            if duration is not None and (type(duration) is not int or duration<=0):
                raise ValueError("duration")
            if audio_status not in ("not_applicable","absent","extracted","extracted_prefix"):
                raise ValueError("audio coverage")
            if (source.kind=="video")==(audio_status=="not_applicable"):
                raise ValueError("audio modality")
            wav=None
            if audio_status in ("extracted","extracted_prefix"):
                wav=_read(root/"audio.wav",MAX_AUDIO_BYTES)
                import io
                with wave.open(io.BytesIO(wav),"rb") as f:
                    if (f.getnchannels(),f.getsampwidth(),f.getframerate())!=(1,2,16000) or not 0<f.getnframes()<=480000:
                        raise ValueError("audio format or duration")
                    if len(f.readframes(f.getnframes()))!=f.getnframes()*2:
                        raise ValueError("incomplete audio")
            key=digest([DECODER_VERSION,source.sha,source.kind,coverage,reason,duration,
                [(f.index,f.timestamp_ms,f.sha256_hex) for f in frames],audio_status,
                hashlib.sha256(wav).hexdigest() if wav else None])
            return Derivation(source.sha,tuple(frames),duration,coverage,reason,audio_status,wav,key)
        except (ValueError,KeyError,TypeError,OSError,wave.Error,EOFError):
            raise StorageError("Decoder output validation failed") from None

def derive_claimed_media(engine,settings,task_id,owner,**kwargs):
    """Read authorized original; derive transient artifacts; recheck before use."""
    with prepare_media_source(engine,settings,task_id,owner,**kwargs) as (source,stream):
        result=decode(source,stream)
    if current_source(engine,task_id,owner)!=source:
        raise StorageError("Media source changed during decoding")
    return result
