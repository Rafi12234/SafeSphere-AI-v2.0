"""SS-019 bounded offline media derivation. No classification or paid calls."""
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import wave
from .ai_media_input import prepare_media_source,current_source,valid_source
from .media_storage import StorageError
from .ai_results import digest

DECODER_VERSION="ss019-pillow13-pyav-v2"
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

def _windows_decoder_job(proc,*,memory_limit=768*1024*1024,cpu_seconds=40):
    """Place the suspended decoder in a bounded Windows Job Object before it runs."""
    import ctypes
    from ctypes import wintypes

    class BasicLimit(ctypes.Structure):
        _fields_=[("PerProcessUserTimeLimit",ctypes.c_longlong),
            ("PerJobUserTimeLimit",ctypes.c_longlong),("LimitFlags",wintypes.DWORD),
            ("MinimumWorkingSetSize",ctypes.c_size_t),("MaximumWorkingSetSize",ctypes.c_size_t),
            ("ActiveProcessLimit",wintypes.DWORD),("Affinity",ctypes.c_size_t),
            ("PriorityClass",wintypes.DWORD),("SchedulingClass",wintypes.DWORD)]
    class IoCounters(ctypes.Structure):
        _fields_=[("ReadOperationCount",ctypes.c_ulonglong),("WriteOperationCount",ctypes.c_ulonglong),
            ("OtherOperationCount",ctypes.c_ulonglong),("ReadTransferCount",ctypes.c_ulonglong),
            ("WriteTransferCount",ctypes.c_ulonglong),("OtherTransferCount",ctypes.c_ulonglong)]
    class ExtendedLimit(ctypes.Structure):
        _fields_=[("BasicLimitInformation",BasicLimit),("IoInfo",IoCounters),
            ("ProcessMemoryLimit",ctypes.c_size_t),("JobMemoryLimit",ctypes.c_size_t),
            ("PeakProcessMemoryUsed",ctypes.c_size_t),("PeakJobMemoryUsed",ctypes.c_size_t)]

    kernel32=ctypes.WinDLL("kernel32",use_last_error=True)
    kernel32.CreateJobObjectW.argtypes=[ctypes.c_void_p,wintypes.LPCWSTR]
    kernel32.CreateJobObjectW.restype=wintypes.HANDLE
    kernel32.SetInformationJobObject.argtypes=[wintypes.HANDLE,ctypes.c_int,ctypes.c_void_p,wintypes.DWORD]
    kernel32.SetInformationJobObject.restype=wintypes.BOOL
    kernel32.AssignProcessToJobObject.argtypes=[wintypes.HANDLE,wintypes.HANDLE]
    kernel32.AssignProcessToJobObject.restype=wintypes.BOOL
    kernel32.CloseHandle.argtypes=[wintypes.HANDLE]
    kernel32.CloseHandle.restype=wintypes.BOOL

    handle=kernel32.CreateJobObjectW(None,None)
    if not handle:
        raise OSError(ctypes.get_last_error(),"CreateJobObjectW failed")
    info=ExtendedLimit()
    info.BasicLimitInformation.LimitFlags=0x00000002|0x00000008|0x00000100|0x00000200|0x00002000
    info.BasicLimitInformation.PerProcessUserTimeLimit=cpu_seconds*10_000_000
    info.BasicLimitInformation.ActiveProcessLimit=1
    info.ProcessMemoryLimit=memory_limit
    info.JobMemoryLimit=memory_limit
    try:
        if not kernel32.SetInformationJobObject(handle,9,ctypes.byref(info),ctypes.sizeof(info)):
            raise OSError(ctypes.get_last_error(),"SetInformationJobObject failed")
        if not kernel32.AssignProcessToJobObject(handle,wintypes.HANDLE(int(proc._handle))):
            raise OSError(ctypes.get_last_error(),"AssignProcessToJobObject failed")
        return kernel32,handle
    except Exception:
        kernel32.CloseHandle(handle)
        raise


def _close_windows_job(job):
    if job:
        job[0].CloseHandle(job[1])


def decode(source,stream):
    if sys.platform not in ("linux","win32") or not valid_source(source):
        raise StorageError("Unsupported decoder environment or source")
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
        child=Path(__file__).with_name("media_decoder_child.py")
        if os.name=="nt":
            system_root=os.environ.get("SystemRoot",r"C:/Windows")
            env={"PATH":os.pathsep.join((str(Path(sys.executable).parent),str(Path(system_root)/"System32"))),
                 "SystemRoot":system_root,"WINDIR":system_root,"TEMP":str(root),"TMP":str(root),"HOME":str(root)}
            flags=0x08000000|0x00000200  # no window, new process group
            proc=subprocess.Popen([sys.executable,"-I",str(child),source.kind,source.mime],cwd=root,env=env,
                stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,creationflags=flags)
            try:
                job=_windows_decoder_job(proc)
            except Exception as exc:
                proc.kill();proc.wait()
                raise StorageError(f"Windows decoder resource isolation unavailable: {type(exc).__name__}: {exc}") from exc
        else:
            env={"PATH":"/usr/bin:/bin","HOME":str(root),"LANG":"C.UTF-8"}
            proc=subprocess.Popen([sys.executable,"-I",str(child),source.kind,source.mime],cwd=root,env=env,
                stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,start_new_session=True)
            job=None
        try:
            if proc.wait(timeout=65)!=0:
                failure=root/"failure.json"
                error_type="unknown"
                if failure.is_file() and not failure.is_symlink() and failure.stat().st_size<=256:
                    try:
                        value=json.loads(failure.read_text(encoding="utf-8"))
                        candidate=value.get("error_type")
                        location=value.get("function")
                        module=value.get("module")
                        filename=value.get("file")
                        line=value.get("line")
                        if isinstance(candidate,str) and candidate.isidentifier():
                            error_type=candidate
                        if (isinstance(location,str) and location.isidentifier()
                                and isinstance(module,str) and module.startswith("av.")
                                and isinstance(filename,str) and filename.endswith((".py",".pyx",".pxd"))
                                and type(line) is int and 0<line<1000):
                            error_type=f"{error_type} at {module}.{location}:{line}"
                    except (OSError,ValueError,TypeError):
                        pass
                raise StorageError(f"Media decoder rejected input ({error_type})")
        except subprocess.TimeoutExpired:
            if os.name=="nt":
                _close_windows_job(job)
                job=None
                proc.wait(timeout=5)
            else:
                os.killpg(proc.pid,signal.SIGKILL);proc.wait()
            raise StorageError("Media decoder deadline exceeded") from None
        finally:
            _close_windows_job(job)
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
