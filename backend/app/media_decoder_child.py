"""Bounded offline decoder subprocess. No credentials, provider calls or DB.

A subprocess and rlimits are defense in depth, not a complete OS sandbox.
Production deployment must isolate this decoder in a non-networked worker
container with a read-only filesystem and a dedicated scratch directory.
"""
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
try:
    import resource
except ImportError:  # Windows has no POSIX rlimit module.
    resource=None
import sys
import warnings

MAX_PIXELS=8_000_000
MAX_GIF_SCAN=64
MAX_FRAMES=16
MAX_VIDEO_SECONDS=30
MAX_JPEG=512_000

def limits():
    # POSIX rlimits add CPU/address-space/file-size caps on Linux. Windows
    # still runs in a private subprocess with a parent wall-clock deadline,
    # bounded input/output sizes and strict image/frame limits; this is not a
    # substitute for the isolated worker container required in production.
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

def run_command(args,root,stdout=None):
    # No shell, no inherited credentials, no remote protocols. stderr may
    # contain untrusted metadata; discard it rather than expose it.
    with (root/"command-output").open("wb") if stdout else open(os.devnull,"wb") as output:
        subprocess.run(args,cwd=root,stdin=subprocess.DEVNULL,stdout=output,
                       stderr=subprocess.DEVNULL,check=True,timeout=25)
    if stdout:
        data=(root/"command-output").read_bytes()
        if len(data)>65536:
            raise ValueError("probe output limit")
        return json.loads(data)

def video(root,mime):
    ffprobe=shutil.which("ffprobe")
    ffmpeg=shutil.which("ffmpeg")
    if not ffprobe or not ffmpeg:
        raise ValueError("FFmpeg tools unavailable")
    container="mov" if mime=="video/mp4" else "matroska"
    source=["-protocol_whitelist","file,pipe","-f",container]
    if container=="mov":
        source+=["-enable_drefs","0","-use_absolute_path","0"]
    probe=run_command([ffprobe,"-v","error","-max_alloc","67108864",*source,
        "-show_entries","stream=index,codec_type,codec_name,width,height:format=duration",
        "-of","json","input"],root,stdout=True)
    streams=probe.get("streams",[])
    visual=[s for s in streams if s.get("codec_type")=="video"]
    audio=[s for s in streams if s.get("codec_type")=="audio"]
    if len(streams)>8 or len(visual)!=1 or len(audio)>1:
        raise ValueError("unsupported stream layout")
    v=visual[0]
    if v.get("codec_name") not in {"h264","hevc","mpeg4","vp8","vp9","av1"}:
        raise ValueError("unsupported codec")
    if not 0<int(v["width"])*int(v["height"])<=MAX_PIXELS:
        raise ValueError("pixel limit")
    if audio and audio[0].get("codec_name") not in {"aac","opus","vorbis","mp3","pcm_s16le"}:
        raise ValueError("unsupported audio codec")
    duration=float(probe["format"]["duration"])
    if not math.isfinite(duration) or not 0<duration<=86400:
        raise ValueError("unknown video duration")
    window=min(duration,MAX_VIDEO_SECONDS)
    interval=max(1.0,window/(MAX_FRAMES-1))
    # Sampling timestamps are nominal offsets on the FPS filter grid, not
    # verified original PTS. Never use these as exact evidence timestamps.
    common=[ffmpeg,"-nostdin","-v","error","-max_alloc","67108864",
            "-threads","1",*source,"-i","input","-t",str(window)]
    run_command([*common,"-map","0:v:0","-an","-sn","-dn","-filter_threads","1",
        "-vf",f"fps=1/{interval:.6f},scale=1024:1024:force_original_aspect_ratio=decrease",
        "-frames:v",str(MAX_FRAMES),"-c:v","mjpeg","-threads","1","-q:v","5",
        "-start_number","0","frame-%03d.jpg"],root)
    files=sorted(root.glob("frame-*.jpg"))
    if not files or len(files)>MAX_FRAMES:
        raise ValueError("no bounded visual frames")
    for path in files:
        if not 0<path.stat().st_size<=MAX_JPEG:
            raise ValueError("frame byte limit")
    audio_state="absent"
    if audio:
        run_command([*common,"-map","0:a:0","-vn","-sn","-dn","-ac","1","-ar","16000",
            "-c:a","pcm_s16le","audio.wav"],root)
        audio_state="extracted_prefix" if duration>window else "extracted"
    return {"coverage":"partial","reason":"sampled_video_untranscribed_audio",
            "frames":[{"index":i,"timestamp_ms":round(i*interval*1000)} for i in range(len(files))],
            "audio":audio_state,"duration_ms":round(duration*1000)}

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
    except Exception:
        # Never serialize decoder diagnostics, metadata or local paths.
        sys.exit(1)
