"""SS-019 independent local OCR and timestamped speech recognition.

No provider requests or extra paid calls. Executables and model weights are
administrator-provisioned, evaluated and isolated. No download at runtime.
Output is an unverified machine transcription, never verbatim legal evidence.
"""
from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
import io,json,os,re,signal,subprocess,sys,wave
from .ai_results import digest

VERSION="ss019-local-ocr-asr-v1"
MAX_OCR_CHARS=600
MAX_TRANSCRIPT_CHARS=3000
MAX_SEGMENTS=64
MAX_MODEL_BYTES=2*1024**3

@dataclass(frozen=True)
class Signals:
    ocr_status:str
    ocr:tuple
    asr_status:str
    transcript:tuple
    model_sha:str|None

    def manifest(self):
        return {"signal_version":VERSION,"ocr_status":self.ocr_status,
            "ocr_method":"tesseract_eng_ben_unverified","ocr":list(self.ocr),
            "asr_status":self.asr_status,"transcript":list(self.transcript),
            "asr_model_sha256":self.model_sha}

    @property
    def key(self):
        return digest(self.manifest())

def _run(args,root,timeout):
    # A separate subprocess applies limits before executing the reviewed binary.
    # Process-group kill includes child processes. OS network isolation is a
    # deployment prerequisite, not promised by subprocess alone.
    output=root/"stdout"
    with output.open("wb") as dst:
        proc=subprocess.Popen([sys.executable,"-I",str(Path(__file__).with_name("media_signal_child.py")),*map(str,args)],
            cwd=root,env={"PATH":"/usr/bin:/bin","HOME":str(root),"LANG":"C.UTF-8","OMP_THREAD_LIMIT":"1"},
            stdin=subprocess.DEVNULL,stdout=dst,stderr=subprocess.DEVNULL,start_new_session=True)
        try:
            if proc.wait(timeout=timeout)!=0:
                raise ValueError("Local signal extractor rejected input")
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid,signal.SIGKILL);proc.wait()
            raise ValueError("Local signal deadline exceeded") from None
    if output.stat().st_size>65536:
        raise ValueError("Local output too large")
    return output.read_bytes()

def _ocr_frame(frame,root,timeout):
    if sha256(frame.jpeg).hexdigest()!=frame.sha256_hex:
        raise ValueError("Frame integrity")
    image=root/"frame.jpg";image.write_bytes(frame.jpeg)
    raw=_run(["/usr/bin/tesseract",image,"stdout","-l","eng+ben","--psm","11"],root,timeout)
    value=raw.decode("utf-8",errors="strict").strip()
    return value[:MAX_OCR_CHARS],len(value)>MAX_OCR_CHARS

@lru_cache(maxsize=4)
def _verified_hash(path,size,mtime_ns,ctime_ns,expected):
    h=sha256()
    with open(path,"rb") as stream:
        for chunk in iter(lambda:stream.read(1024*1024),b""):
            h.update(chunk)
    stat=Path(path).stat()
    return h.hexdigest()==expected and (stat.st_size,stat.st_mtime_ns,stat.st_ctime_ns)==(size,mtime_ns,ctime_ns)

def verified_model(settings):
    # Configuration is trusted server deployment input, not comment/user data.
    expected=settings.ai_asr_model_sha256
    if not re.fullmatch(r"[0-9a-f]{64}",expected or ""):
        raise ValueError("Approved ASR model checksum required")
    model=Path(settings.ai_asr_model_path)
    cli=Path(settings.ai_asr_cli_path)
    if not model.is_absolute() or not cli.is_absolute() or not model.is_file() or not cli.is_file() or not os.access(cli,os.X_OK):
        raise ValueError("Local ASR deployment unavailable")
    stat=model.stat()
    if not 0<stat.st_size<=MAX_MODEL_BYTES or not _verified_hash(str(model),stat.st_size,stat.st_mtime_ns,stat.st_ctime_ns,expected):
        raise ValueError("ASR model checksum mismatch")
    return model,cli,expected

def parse_transcript(raw,clip_ms):
    if len(raw)>65536 or not 0<clip_ms<=30000:
        raise ValueError("ASR output bound")
    data=json.loads(raw)
    rows=data["transcription"]
    if not isinstance(rows,list) or len(rows)>MAX_SEGMENTS:
        raise ValueError("ASR segment bound")
    result=[];last=0;remaining=MAX_TRANSCRIPT_CHARS;truncated=False
    for row in rows:
        start,end=row["offsets"]["from"],row["offsets"]["to"]
        value=row["text"]
        if type(start) is not int or type(end) is not int or not last<=start<=end<=clip_ms+1000 or not isinstance(value,str):
            raise ValueError("Invalid ASR segment offsets")
        last=end
        value=value.strip()
        if not value:
            continue
        if len(value)>remaining:
            truncated=True
        if remaining:
            result.append({"start_ms":min(start,clip_ms),"end_ms":min(end,clip_ms),"text":value[:remaining]})
            remaining-=len(value[:remaining])
    return tuple(result),truncated

def _asr(derivation,settings,root):
    model,cli,checksum=verified_model(settings)
    wav=derivation.audio_wav
    if not wav or len(wav)>1_000_000:
        raise ValueError("Audio unavailable")
    with wave.open(io.BytesIO(wav),"rb") as audio:
        if (audio.getnchannels(),audio.getsampwidth(),audio.getframerate())!=(1,2,16000):
            raise ValueError("Unexpected audio format")
        clip_ms=round(audio.getnframes()/16)
    source=root/"audio.wav";source.write_bytes(wav)
    _run([cli,"-m",model,"-f",source,"-l","auto","-t","2","-oj","-of",root/"asr"],root,90)
    out=root/"asr.json"
    if not out.is_file() or out.is_symlink() or out.stat().st_size>65536:
        raise ValueError("Missing bounded ASR output")
    segments,truncated=parse_transcript(out.read_bytes(),clip_ms)
    status="partial" if derivation.audio_status=="extracted_prefix" or truncated else "transcribed"
    return status,segments,checksum

def extract(derivation,settings):
    """Bounded sequential OCR with dedup, and ASR of the extracted audio prefix."""
    ocr=[];seen={};failed=False;deadline=monotonic()+45
    asr_status="not_applicable" if derivation.audio_status=="not_applicable" else "absent" if derivation.audio_status=="absent" else "unavailable"
    transcript=();checksum=None
    with TemporaryDirectory(prefix="safesphere-signals-") as name:
        root=Path(name)
        for frame in derivation.frames:
            try:
                remaining=deadline-monotonic()
                if remaining<=0:
                    raise ValueError("OCR deadline")
                if frame.sha256_hex not in seen:
                    seen[frame.sha256_hex]=_ocr_frame(frame,root,min(6,remaining))
                value,truncated=seen[frame.sha256_hex]
                failed=failed or truncated
                ocr.append({"frame_index":frame.index,"timestamp_ms":frame.timestamp_ms,"text":value})
            except (ValueError,OSError,UnicodeError):
                failed=True
        if derivation.audio_status in ("extracted","extracted_prefix"):
            try:
                asr_status,transcript,checksum=_asr(derivation,settings,root)
            except (ValueError,OSError,KeyError,TypeError,wave.Error,EOFError):
                asr_status="unavailable"
    return Signals("partial" if failed else "processed",tuple(ocr),asr_status,transcript,checksum)
