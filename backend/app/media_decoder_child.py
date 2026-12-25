"""Bounded offline decoder subprocess. No credentials, provider calls or DB.

A subprocess and rlimits are defense in depth, not a complete OS sandbox.
Production deployment must isolate this decoder in a non-networked worker
container with a read-only filesystem and a dedicated scratch directory.
"""
import json
import math
import os
import io
import wave
from pathlib import Path
try:
    import resource
except ImportError:  # Windows: resource limits are applied by the parent Job Object.
    resource=None
import sys
import warnings

MAX_PIXELS=8_000_000
MAX_GIF_SCAN=64
MAX_FRAMES=16
MAX_VIDEO_SECONDS=30
MAX_JPEG=512_000

def limits():
    if resource is not None:
        resource.setrlimit(resource.RLIMIT_CORE,(0,0))
        resource.setrlimit(resource.RLIMIT_CPU,(40,40))
        resource.setrlimit(resource.RLIMIT_AS,(768*1024*1024,768*1024*1024))
        resource.setrlimit(resource.RLIMIT_FSIZE,(16*1024*1024,16*1024*1024))
        resource.setrlimit(resource.RLIMIT_NOFILE,(64,64))
    os.umask(0o077)

def pillow():
    from PIL import Image,ImageOps
    Image.MAX_IMAGE_PIXELS=MAX_PIXELS
    warnings.simplefilter("error",Image.DecompressionBombWarning)
    return Image,ImageOps

def save_frame(image,path):
    Image,ImageOps=pillow()
    if image.width*image.height>MAX_PIXELS:
        raise ValueError("pixel limit")
    image=ImageOps.exif_transpose(image)
    image.thumbnail((1024,1024),Image.Resampling.LANCZOS)
    if image.mode in ("RGBA","LA") or "transparency" in image.info:
        foreground=image.convert("RGBA")
        background=Image.new("RGBA",foreground.size,"white")
        background.alpha_composite(foreground)
        image=background.convert("RGB")
    else:
        image=image.convert("RGB")
    image.save(path,format="JPEG",quality=80,optimize=False)
    if not 0<path.stat().st_size<=MAX_JPEG:
        raise ValueError("frame byte limit")

def image_or_gif(root,kind,mime):
    Image,_=pillow()
    formats={"image/jpeg":"JPEG","image/png":"PNG","image/webp":"WEBP","image/gif":"GIF"}
    frames=[]
    with Image.open(root/"input",formats=[formats[mime]]) as im:
        if im.width*im.height>MAX_PIXELS:
            raise ValueError("pixel limit")
        if kind=="image":
            if getattr(im,"is_animated",False):
                raise ValueError("animated image requires separate modality")
            im.load()
            save_frame(im,root/"frame-000.jpg")
            return {"coverage":"complete","reason":"still_image","frames":[{"index":0,"timestamp_ms":0}],
                    "audio":"not_applicable","duration_ms":None}
        # A first bounded pass records frame durations, including GIF disposal.
        # Do not query n_frames, which may scan arbitrarily long animations.
        elapsed=0
        timing_known=True
        complete=False
        for index in range(MAX_GIF_SCAN+1):
            try:
                im.seek(index)
            except EOFError:
                complete=True
                break
            if index==MAX_GIF_SCAN:
                break
            duration=im.info.get("duration")
            frames.append({"index":index,"timestamp_ms":elapsed if timing_known else None})
            if type(duration) is not int or not 0<duration<=60000:
                timing_known=False
            elif timing_known:
                elapsed+=duration
        if not frames:
            raise ValueError("empty animation")
        count=len(frames)
        chosen=list(range(count)) if count<=MAX_FRAMES else sorted({round(i*(count-1)/(MAX_FRAMES-1)) for i in range(MAX_FRAMES)})
        selected=[]
        # Sequential seek decodes composited frames; do not expose palette or
        # delta patches as if they were complete images.
        im.seek(0)
        for index in chosen:
            im.seek(index)
            im.load()
            save_frame(im,root/f"frame-{len(selected):03d}.jpg")
            selected.append(frames[index])
        full=complete and count==len(chosen) and timing_known
        return {"coverage":"complete" if full else "partial",
                "reason":"all_gif_frames" if full else "bounded_gif_sampling_or_unknown_timing",
                "frames":selected,"audio":"not_applicable",
                "duration_ms":elapsed if complete and timing_known else None}

def video(root,mime):
    """Decode bounded video frames and optional audio in one PyAV container session."""
    import av
    options={"protocol_whitelist":"file,pipe","max_alloc":"67108864"}
    audio_state="absent"
    pcm=bytearray()
    with av.open(str(root/"input"),mode="r",options=options) as container:
        # Select streams through FFmpeg's best-stream lookup instead of
        # iterating the Python stream collection (which is fragile on Windows).
        v=container.streams.best("video")
        audio_stream=container.streams.best("audio")
        if v is None:
            raise ValueError("video stream unavailable")
        audio=[audio_stream] if audio_stream is not None else []
        if v.codec_context.name not in {"h264","hevc","mpeg4","vp8","vp9","av1"}:
            raise ValueError("unsupported video codec")
        if not 0<int(v.codec_context.width)*int(v.codec_context.height)<=MAX_PIXELS:
            raise ValueError("pixel limit")
        if audio and audio[0].codec_context.name not in {"aac","opus","vorbis","mp3","pcm_s16le"}:
            raise ValueError("unsupported audio codec")
        duration_us=container.duration
        if duration_us is not None:
            duration=float(duration_us)/av.time_base
        elif v.duration is not None and v.time_base is not None:
            duration=float(v.duration*v.time_base)
        else:
            raise ValueError("unknown video duration")
        if not math.isfinite(duration) or not 0<duration<=86400:
            raise ValueError("unknown video duration")
        window=min(duration,MAX_VIDEO_SECONDS)
        interval=max(1.0,window/(MAX_FRAMES-1))
        selected=[]
        next_sample=0.0
        for frame in container.decode(video=v.index):
            stamp=frame.time
            if stamp is not None:
                stamp=float(stamp)
                if not math.isfinite(stamp) or stamp<0:
                    continue
                if stamp>window:
                    break
            elif selected:
                continue
            if not selected or (stamp is not None and stamp+0.000001>=next_sample):
                save_frame(frame.to_image(),root/f"frame-{len(selected):03d}.jpg")
                selected.append({"index":len(selected),"timestamp_ms":round(len(selected)*interval*1000)})
                next_sample=len(selected)*interval
                if len(selected)>=MAX_FRAMES:
                    break
        if not selected:
            raise ValueError("no bounded visual frames")

        if audio:
            samples=0
            resampler=av.AudioResampler(format="s16",layout="mono",rate=16000)
            def collect(converted_frames):
                nonlocal samples
                for converted in converted_frames or ():
                    remaining=480000-samples
                    if remaining<=0:
                        break
                    count=min(converted.samples,remaining)
                    if not converted.planes:
                        raise ValueError("audio frame has no samples")
                    chunk=converted.planes[0].to_bytes()[:count*2]
                    if len(chunk)!=count*2:
                        raise ValueError("incomplete audio frame")
                    pcm.extend(chunk)
                    samples+=count
                    if len(pcm)>MAX_AUDIO_BYTES-44:
                        raise ValueError("audio byte limit")
            container.seek(0)
            audio_stream=audio[0]
            for frame in container.decode(audio=audio_stream.index):
                stamp=frame.time
                if stamp is not None and float(stamp)>window:
                    break
                collect(resampler.resample(frame))
                if samples>=480000:
                    break
            if samples<480000:
                collect(resampler.resample(None))
            if samples<=0:
                raise ValueError("audio stream contained no decodable samples")
            audio_state="extracted_prefix" if duration>window else "extracted"

    if audio_state!="absent":
        audio_buffer=io.BytesIO()
        with wave.open(audio_buffer,"wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(16000)
            wav.writeframes(bytes(pcm))
        audio_bytes=audio_buffer.getvalue()
        if not 0<len(audio_bytes)<=MAX_AUDIO_BYTES:
            raise ValueError("audio byte limit")
        (root/"audio.wav").write_bytes(audio_bytes)

    return {"coverage":"partial","reason":"sampled_video_untranscribed_audio",
            "frames":selected,"audio":audio_state,"duration_ms":round(duration*1000)}

def main():
    limits()
    root=Path.cwd()
    kind,mime=sys.argv[1:]
    if kind not in ("image","gif","video"):
        raise ValueError("unsupported input")
    result=video(root,mime) if kind=="video" else image_or_gif(root,kind,mime)
    (root/"manifest.json").write_text(json.dumps(result,separators=(",",":")),encoding="utf-8")

if __name__=="__main__":
    try:
        main()
    except Exception as exc:
        # Expose only the exception class for bounded diagnostics; never serialize
        # decoder messages, untrusted metadata, source paths or frame contents.
        try:
            tb=exc.__traceback__
            while tb is not None and tb.tb_next is not None:
                tb=tb.tb_next
            (Path.cwd()/"failure.json").write_text(
                json.dumps({"error_type":type(exc).__name__,
                    "function":tb.tb_frame.f_code.co_name if tb else "unknown",
                    "module":tb.tb_frame.f_globals.get("__name__","unknown") if tb else "unknown",
                    "file":Path(tb.tb_frame.f_code.co_filename).name if tb else "unknown",
                    "line":tb.tb_lineno if tb else 0},separators=(",",":")),encoding="utf-8")
        except Exception:
            pass
        sys.exit(1)
