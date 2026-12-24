"""Conservative Bengali/English read-only context suggestion; no automatic actions."""
import re
from uuid import UUID
UUID_RE=re.compile(r"(?<![0-9a-fA-F])[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}(?![0-9a-fA-F])")
def suggest(question):
    q=question.casefold().strip()
    if not q:return {"status":"clarify","message":"Enter a question"}
    if re.search(r"\b(approve|send|submit|delete|ban|export|start|revise|change)\b",q) or any(x in q for x in ("অনুমোদন","পাঠাও","পাঠান","মুছে","শুরু","সংশোধন")):
        return {"status":"clarify","message":"Use the relevant authorized analysis or report review screen for actions."}
    ids=list(dict.fromkeys(str(UUID(v)) for v in UUID_RE.findall(q)))
    def result(server,tool,args=None,required=None):
        return {"status":"suggested","server":server,"tool":tool,"arguments":args or {},"required":required or []}
    if re.search(r"\b(law|legal|policy|statute|laws)\b",q) or any(x in q for x in ("আইন","নীতি","ধারা")):
        return result("policy","search",{"query":question[:300],"language":"bn" if any("\u0980"<=c<="\u09ff" for c in q) else "en"},["as_of"])
    if re.search(r"\b(report|pdf)\b",q) or "রিপোর্ট" in q or "প্রতিবেদন" in q:
        return result("safety","get_report_version",{},["case_id","report_id"])
    if re.search(r"\b(comment|comments)\b",q) or "মন্তব্য" in q or "কমেন্ট" in q:
        return result("social","list_comments",{"post_id":ids[0]} if len(ids)==1 else {},[] if len(ids)==1 else ["post_id"])
    if re.search(r"\b(progress|budget|cost|analysis|run)\b",q) or any(x in q for x in ("অগ্রগতি","খরচ","বিশ্লেষণ")):
        return result("social","get_analysis_run",{"job_id":ids[0]} if len(ids)==1 else {},[] if len(ids)==1 else ["job_id"])
    if re.search(r"\b(incident|incidents|findings)\b",q) or "ঘটনা" in q:return result("safety","get_scan_summary")
    if re.search(r"\b(case|cases|evidence)\b",q) or any(x in q for x in ("কেস","প্রমাণ")):
        return result("safety","get_case",{"case_id":ids[0]}) if len(ids)==1 else result("safety","list_cases")
    if re.search(r"\b(post|posts)\b",q) or "পোস্ট" in q:return result("social","list_posts")
    return {"status":"clarify","message":"Choose stored posts, comments, analysis progress, incidents, evidence, reports or public policy."}
def summary(tool,selected):
    if not selected:return "No relevant retained references were returned. More context may be needed."
    if tool=="get_analysis_run":
        return "Stored analysis status: "+str(selected[0].get("status","unknown"))+". Recorded budget and usage are in the reference."
    if tool=="get_report_version":
        v=selected[0]
        return "Stored report version "+str(v.get("version","unknown"))+"; status "+str(v.get("status","unknown"))+". Internal review is not delivery approval."
    if tool in ("search","verify_citations","get_official_source"):
        return "Review returned source verification details. Exact quotations do not establish legal applicability."
    return f"Showing {len(selected)} retained reference(s) from this bounded lookup. This is not a complete corpus count or a legal conclusion."
