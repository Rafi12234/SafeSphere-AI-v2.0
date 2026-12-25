"""Escaped static report renderer. No user HTML, external asset fetch, script or attachment execution."""
from html import escape
from hashlib import sha256
from datetime import datetime
import os
from zoneinfo import ZoneInfo
import subprocess

RENDERER="weasyprint-linux-reportlab-windows-v2"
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

def _font_paths():
    """Find a locally installed Bengali font without requiring Pango/Fontconfig on Windows."""
    from pathlib import Path
    import os
    configured=os.environ.get("SAFESPHERE_BENGALI_FONT")
    if configured:
        regular=Path(configured)
        if regular.is_file():
            return regular,regular
        raise ValueError("Configured Bengali font file is unavailable")
    if os.name=="nt":
        root=Path(os.environ.get("WINDIR",r"C:/Windows"))/"Fonts"
        regular=root/"Nirmala.ttf"
        bold=root/"Nirmalab.ttf"
        if regular.is_file():
            return regular,bold if bold.is_file() else regular
        raise ValueError("Windows Bengali font Nirmala UI is unavailable; set SAFESPHERE_BENGALI_FONT")
    match=subprocess.run(["fc-match","-f","%{file}","Noto Sans Bengali"],capture_output=True,text=True,timeout=5,check=True)
    regular=Path(match.stdout.strip())
    if not regular.is_file():
        raise ValueError("Noto Sans Bengali report font unavailable")
    bold_match=subprocess.run(["fc-match","-f","%{file}","Noto Sans Bengali:style=Bold"],capture_output=True,text=True,timeout=5,check=True)
    bold=Path(bold_match.stdout.strip())
    return regular,bold if bold.is_file() else regular


_FONT_REGULAR="SafeSphereBengali"
_FONT_BOLD="SafeSphereBengaliBold"


def _register_fonts():
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    regular,bold=_font_paths()
    try:
        pdfmetrics.getFont(_FONT_REGULAR)
    except KeyError:
        pdfmetrics.registerFont(TTFont(_FONT_REGULAR,str(regular),shapable=True))
    try:
        pdfmetrics.getFont(_FONT_BOLD)
    except KeyError:
        pdfmetrics.registerFont(TTFont(_FONT_BOLD,str(bold),shapable=True))
    if not pdfmetrics.getFont(_FONT_REGULAR).shapable:
        raise ValueError("ReportLab HarfBuzz shaping support is unavailable")
    pdfmetrics.registerFontFamily("SafeSphereBengali",normal=_FONT_REGULAR,bold=_FONT_BOLD,
                                  italic=_FONT_REGULAR,boldItalic=_FONT_BOLD)
    return regular,bold


def check_font():
    """Check the renderer and Bengali font for the current operating system."""
    if os.name=="nt":
        import reportlab  # noqa: F401
        import uharfbuzz  # noqa: F401
        _register_fonts()
        return
    match=subprocess.run(["fc-match","-f","%{file}","Noto Sans Bengali"],
        capture_output=True,text=True,timeout=5,check=True)
    from pathlib import Path
    if not Path(match.stdout.strip()).is_file():
        raise ValueError("Noto Sans Bengali report font unavailable")
    from weasyprint import HTML  # noqa: F401


def _paragraph_text(value):
    return e(value).replace("\r\n","\n").replace("\\n","<br/>").replace("\n","<br/>")


def render(manifest):
    """Render a bounded static PDF with the native platform renderer."""
    if os.name!="nt":
        from weasyprint import HTML
        def deny(*args,**kwargs):
            raise ValueError("External PDF resource prohibited")
        raw=HTML(string=html_report(manifest),url_fetcher=deny).write_pdf()
        if not raw.startswith(b"%PDF-") or not 0<len(raw)<=MAX_PDF:
            raise ValueError("PDF output bound")
        return raw
    from io import BytesIO
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_LEFT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import SimpleDocTemplate,Paragraph,Spacer,Table,TableStyle,KeepTogether

    check_font()
    regular=ParagraphStyle("SafeSphereBody",fontName=_FONT_REGULAR,fontSize=9.2,leading=13.5,
        textColor=colors.HexColor("#182331"),spaceAfter=4,shaping=True,splitLongWords=1)
    small=ParagraphStyle("SafeSphereSmall",parent=regular,fontSize=7.3,leading=10,
        textColor=colors.HexColor("#465667"),spaceAfter=3)
    title=ParagraphStyle("SafeSphereTitle",parent=regular,fontName=_FONT_BOLD,fontSize=19,
        leading=25,textColor=colors.HexColor("#183b51"),spaceAfter=8)
    h2=ParagraphStyle("SafeSphereH2",parent=regular,fontName=_FONT_BOLD,fontSize=12,
        leading=16,textColor=colors.HexColor("#183b51"),spaceBefore=10,spaceAfter=5)
    h3=ParagraphStyle("SafeSphereH3",parent=regular,fontName=_FONT_BOLD,fontSize=9.5,
        leading=13,spaceBefore=6,spaceAfter=2)
    quote=ParagraphStyle("SafeSphereQuote",parent=regular,fontSize=8.8,leading=12.5,
        backColor=colors.HexColor("#f5f7f8"),borderColor=colors.HexColor("#9aaab5"),
        borderWidth=0.8,borderPadding=6,leftIndent=5,rightIndent=4,spaceBefore=3,spaceAfter=6)
    warning=ParagraphStyle("SafeSphereWarning",parent=regular,borderColor=colors.HexColor("#a8b5bc"),
        borderWidth=0.8,borderPadding=7,spaceBefore=3,spaceAfter=8)

    story=[]
    def para(value,style=regular):
        story.append(Paragraph(_paragraph_text(value),style))
    def section(value):
        story.append(Paragraph(_paragraph_text(value),h2))
    def quote_block(value):
        story.append(Paragraph(_paragraph_text(value),quote))
    def footer(canvas,doc):
        canvas.saveState()
        canvas.setFont(_FONT_REGULAR,7)
        canvas.setFillColor(colors.HexColor("#465667"))
        canvas.drawString(17*mm,10*mm,"SafeSphere AI · Human review required")
        canvas.drawRightString(A4[0]-17*mm,10*mm,f"Page {doc.page}")
        canvas.restoreState()

    para("Evidence report / প্রমাণ প্রতিবেদন",title)
    para("Draft for human review only. This report does not determine legal guilt, authenticate identity, prove admissibility, or submit a complaint.",warning)
    para(manifest.get("title","Evidence report"),h3)
    para("Case "+str(manifest.get("case_id","Not available"))+" · Report "+str(manifest.get("report_id","Not available"))+
         " · Version "+str(manifest.get("version","Not available"))+
         "\\nCreated (UTC): "+str(manifest.get("generated_at","Not available"))+
         "\\nManifest SHA-256: "+str(manifest.get("input_hash","Not available")),small)

    section("Scope and human review")
    para(manifest.get("review_note","Not available"))
    para("Requested action (reviewer supplied): "+str(manifest.get("requested_action","Not available")))
    para("Preparation: "+str(manifest.get("mode","Not available"))+
         " · Review focus: "+", ".join(manifest.get("focus",[])))

    section("Chronology and original captured evidence")
    for entry in manifest.get("evidence",[]):
        m=entry.get("manifest",{})
        assessment=m.get("assessment",{}).get("payload",{})
        para("Evidence "+str(entry.get("id","Not available")),h3)
        para("Comment "+str(m.get("provider_comment_id","Not available"))+
             " · Post "+str(m.get("provider_post_id","Not available"))+
             " · Source version "+str(m.get("content_version","Not available"))+
             "\\nPublished UTC: "+str(m.get("published_at","Not available"))+
             "\\nBangladesh time: "+dhaka(m.get("published_at"))+
             "\\nSelected UTC: "+str(m.get("selected_at","Not available"))+
             "\\nSource version hash: "+str(m.get("source_hash","Not available"))+
             "\\nSnapshot SHA-256: "+str(entry.get("sha256","Not available")),small)
        para("Available display name (not verified identity): "+str(m.get("author_display_name","Not available")))
        para("Original link: "+str(m.get("permalink","Not available")),small)
        quote_block(m.get("text","Not available"))
        if m.get("scoped_provider_author_id"):
            para("Page-scoped author identifier (not verified identity): "+str(m["scoped_provider_author_id"]),small)
        if m.get("manual_profile_url"):
            para("Operator-supplied profile link (unverified): "+str(m["manual_profile_url"]),small)
        para("Stored post context at selection: "+str(m.get("post_caption","Not available")))
        para("Stored parent context at selection: "+str(m.get("parent_text","Not available")))
        para("Attachment: "+str(m.get("attachment_status","Not available")))
        attachment=m.get("attachment")
        if attachment:
            para("Retained rendition hash: "+str(attachment.get("sha256","Not available"))+
                 " · "+str(attachment.get("mime","Not available"))+
                 " · "+str(attachment.get("bytes","Not available"))+" bytes (not attached to PDF)",small)
        para("AI assessment (not original evidence): "+str(assessment.get("primary_label","Not available"))+
             " · "+str(assessment.get("severity","Not available"))+
             " · "+str(assessment.get("coverage","Not available"))+
             "\\n"+str(assessment.get("explanation","Not available")))
        para("Source was "+("current" if entry.get("source_current") else "changed/unavailable")+
             " when report requested.",small)
        for span in assessment.get("evidence_spans",[])[:20]:
            quote_block("Exact text evidence: "+str(span.get("quote","Not available")))
        for obs in assessment.get("observations",[])[:16]:
            para("Frame "+str(obs.get("frame_index","Not available"))+": "+
                 str(obs.get("observation","Not available"))+
                 " · Machine-read text (unverified): "+str(obs.get("visible_text","Not available")))

    section("Legal source passages — not legal findings")
    para("Applicability date requested: "+str(manifest.get("as_of","Not available"))+
         " · "+str(manifest.get("policy_status","Not available")))
    citations=manifest.get("citations",[])
    if not citations:
        para("No verified applicable passage available. Abstain from legal claims; request legal review.")
    for item in citations:
        source=item.get("source",{})
        para(source.get("title","Not available"),h3)
        para(str(source.get("issuer","Not available"))+" · "+
             str(source.get("section_label","Not available"))+
             "\\n"+str(source.get("canonical_url","Not available"))+
             "\\nVersion "+str(source.get("version_id","Not available"))+
             " · Chunk "+str(source.get("id","Not available"))+
             " · Exact source offsets "+str(item.get("quote_start","Not available"))+
             "–"+str(item.get("quote_end","Not available")),small)
        quote_block(item.get("quote","Not available"))

    section("Limitations and retention")
    para("Hashes demonstrate integrity since capture, not authenticity. Captures may be partial and context may have changed. Machine observations require review. Source passages are verified for exact text, not legal relevance. No external delivery is authorized.")
    para("Retention deadline: "+str(manifest.get("retention_until","Not available")))

    output=BytesIO()
    doc=SimpleDocTemplate(output,pagesize=A4,rightMargin=17*mm,leftMargin=17*mm,
        topMargin=17*mm,bottomMargin=18*mm,title="SafeSphere evidence report",
        author="SafeSphere AI")
    doc.build(story,onFirstPage=footer,onLaterPages=footer)
    raw=output.getvalue()
    if not raw.startswith(b"%PDF-") or not 0<len(raw)<=MAX_PDF:
        raise ValueError("PDF output bound")
    return raw
