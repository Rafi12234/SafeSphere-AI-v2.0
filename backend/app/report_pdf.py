"""Escaped static report renderer. No user HTML, external asset fetch, script or attachment execution."""
from html import escape
from hashlib import sha256
from datetime import datetime
from zoneinfo import ZoneInfo
import subprocess

RENDERER="weasyprint-70.0-noto-bengali-v1"
MAX_PDF=8*1024*1024
def e(value):
    return escape(str(value) if value is not None else "Not available",quote=True)
def dhaka(value):
    try:
        return datetime.fromisoformat(value).astimezone(ZoneInfo("Asia/Dhaka")).isoformat()
    except (ValueError,TypeError): return "Not available"

def html_report(manifest):
    out=["<!doctype html><html lang='en'><meta charset='utf-8'><title>SafeSphere evidence report</title>",
         """<style>
@page {size:A4;margin:18mm 17mm 19mm; @bottom-left {content:"SafeSphere AI · Human review required";font-size:8pt;color:#555} @bottom-right {content:"Page " counter(page) " / " counter(pages);font-size:8pt;color:#555}}
body{font:10.5pt "Noto Sans","Noto Sans Bengali",sans-serif;color:#182331;line-height:1.45}
h1{font-size:22pt;color:#183b51;margin:0 0 8pt} h2{font-size:14pt;color:#183b51;border-bottom:1px solid #b6c3cb;padding-bottom:3pt;margin-top:16pt}
h3{font-size:11pt;margin-bottom:2pt} p{margin:5pt 0;white-space:pre-wrap;overflow-wrap:anywhere}
.small{font-size:8.5pt;color:#465667} .quote{border-left:2px solid #9aaab5;padding:5pt 8pt;background:#f5f7f8;white-space:pre-wrap;overflow-wrap:anywhere}
.warning{border:1px solid #a8b5bc;padding:8pt} .entry{margin-bottom:12pt} a{color:#244b70}
</style><body><h1>Evidence report / প্রমাণ প্রতিবেদন</h1>
<p class='warning'>Draft for human review only. This report does not determine legal guilt, authenticate identity, prove admissibility, or submit a complaint.</p>"""]
    out.append("<p>"+e(manifest["title"])+"</p><p class='small'>Case "+e(manifest["case_id"])+" · Report "+e(manifest["report_id"])+" · Version "+e(manifest["version"])+"\nCreated (UTC): "+e(manifest["generated_at"])+"\nManifest SHA-256: "+e(manifest["input_hash"])+"</p>")
    out.append("<h2>Scope and human review</h2><p>"+e(manifest["review_note"])+"</p><p>Requested action (reviewer supplied): "+e(manifest["requested_action"])+"</p><p>Preparation: "+e(manifest["mode"])+" · Review focus: "+e(", ".join(manifest["focus"]))+"</p>")
    out.append("<h2>Chronology and original captured evidence</h2>")
    for entry in manifest["evidence"]:
        m=entry["manifest"];a=m.get("assessment",{}).get("payload",{})
        out.append("<div class='entry'><h3>Evidence "+e(entry["id"])+"</h3><p class='small'>Comment "+e(m["provider_comment_id"])+" · Post "+e(m["provider_post_id"])+" · Source version "+e(m["content_version"])+"\nPublished UTC: "+e(m["published_at"])+"\nBangladesh time: "+e(dhaka(m["published_at"]))+"\nSelected UTC: "+e(m["selected_at"])+"\nSource version hash: "+e(m["source_hash"])+"\nSnapshot SHA-256: "+e(entry["sha256"])+"</p>")
        out.append("<p>Available display name (not verified identity): "+e(m["author_display_name"])+"</p><p>Original link: "+e(m["permalink"])+"</p><p class='quote'>"+e(m["text"])+"</p>")
        if m.get("scoped_provider_author_id"):
            out.append("<p class='small'>Page-scoped author identifier (not verified identity): "+e(m["scoped_provider_author_id"])+"</p>")
        if m.get("manual_profile_url"):
            out.append("<p class='small'>Operator-supplied profile link (unverified): "+e(m["manual_profile_url"])+"</p>")
        out.append("<p>Stored post context at selection: "+e(m["post_caption"])+"</p><p>Stored parent context at selection: "+e(m["parent_text"])+"</p>")
        out.append("<p>Attachment: "+e(m["attachment_status"])+"</p>")
        if m["attachment"]: out.append("<p class='small'>Retained rendition hash: "+e(m["attachment"]["sha256"])+" · "+e(m["attachment"]["mime"])+" · "+e(m["attachment"]["bytes"])+" bytes (not attached to PDF)</p>")
        out.append("<p>AI assessment (not original evidence): "+e(a.get("primary_label"))+" · "+e(a.get("severity"))+" · "+e(a.get("coverage"))+"\n"+e(a.get("explanation"))+"</p><p class='small'>Source was "+("current" if entry["source_current"] else "changed/unavailable")+" when report requested.</p></div>")
        for span in a.get("evidence_spans",[])[:20]:
            out.append("<p class='quote'>Exact text evidence: "+e(span.get("quote"))+"</p>")
        for obs in a.get("observations",[])[:16]:
            out.append("<p>Frame "+e(obs.get("frame_index"))+": "+e(obs.get("observation"))+" · Machine-read text (unverified): "+e(obs.get("visible_text"))+"</p>")
    out.append("<h2>Legal source passages — not legal findings</h2><p>Applicability date requested: "+e(manifest["as_of"])+" · "+e(manifest["policy_status"])+"</p>")
    if not manifest["citations"]:out.append("<p>No verified applicable passage available. Abstain from legal claims; request legal review.</p>")
    for item in manifest["citations"]:
        s=item["source"]
        out.append("<h3>"+e(s["title"])+"</h3><p class='small'>"+e(s["issuer"])+" · "+e(s["section_label"])+"\n"+e(s["canonical_url"])+"\nVersion "+e(s["version_id"])+" · Chunk "+e(s["id"])+" · Exact source offsets "+e(item["quote_start"])+"–"+e(item["quote_end"])+"</p><p class='quote'>"+e(item["quote"])+"</p>")
    out.append("<h2>Limitations and retention</h2><p>Hashes demonstrate integrity since capture, not authenticity. Captures may be partial and context may have changed. Machine observations require review. Source passages are verified for exact text, not legal relevance. No external delivery is authorized.</p><p>Retention deadline: "+e(manifest["retention_until"])+"</p></body></html>")
    return "".join(out)

def check_font():
    # Fail closed when deployment lacks Bengali-capable fonts.
    match=subprocess.run(["fc-match","-f","%{family}","Noto Sans Bengali"],capture_output=True,text=True,timeout=5,check=True)
    if "Noto Sans Bengali" not in match.stdout: raise ValueError("Bengali report font unavailable")


def render(manifest):
    check_font()
    from weasyprint import HTML
    def deny(*args,**kwargs): raise ValueError("External PDF resource prohibited")
    raw=HTML(string=html_report(manifest),url_fetcher=deny).write_pdf()
    if not raw.startswith(b"%PDF-") or not 0<len(raw)<=MAX_PDF: raise ValueError("PDF output bound")
    return raw
