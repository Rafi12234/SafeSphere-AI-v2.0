"""SS-025 exact legal citation verification; never equate a matching quote with legal applicability."""
from datetime import date,datetime,timezone
from uuid import UUID
from sqlalchemy import text
from pydantic import BaseModel,ConfigDict,Field
from .policy_retrieval import hash_text,APPLICABLE,SELECT,JOIN

class Citation(BaseModel):
    model_config=ConfigDict(extra="forbid")
    chunk_id:UUID
    version_id:UUID
    body_hash:str=Field(pattern=r"^[0-9a-f]{64}$")
    start:int=Field(ge=0,strict=True)
    end:int=Field(gt=0,strict=True)
    quote:str=Field(min_length=1,max_length=1800)

def verify(db,citation,as_of,language):
    if not isinstance(citation,Citation): citation=Citation.model_validate(citation)
    if not isinstance(as_of,date) or as_of>date.today() or language not in ("bn","en"):
        raise ValueError("Valid applicability date and language required")
    row=db.execute(text(SELECT+",v.document_text"+JOIN+" WHERE "+APPLICABLE+
        " AND ch.id=:id AND v.id=:version"),{"id":citation.chunk_id,"version":citation.version_id,
        "asof":as_of,"lang":language}).mappings().one_or_none()
    if not row: return {"verified":False,"reason":"source_missing_stale_withdrawn_or_not_applicable"}
    if (row["body_hash"]!=citation.body_hash or hash_text(row["body"])!=citation.body_hash
        or hash_text(row["document_text"])!=row["document_sha256"]
        or row["document_text"][row["start_offset"]:row["end_offset"]]!=row["body"]):
        return {"verified":False,"reason":"source_integrity_mismatch"}
    if not 0<=citation.start<citation.end<=len(row["body"]) or row["body"][citation.start:citation.end]!=citation.quote:
        return {"verified":False,"reason":"quotation_mismatch"}
    return {"verified":True,"source":{k:v for k,v in row.items() if k not in ("document_text","body","fresh_until")},
        "quote":citation.quote,"quote_start":row["start_offset"]+citation.start,"quote_end":row["start_offset"]+citation.end,
        "applicability_date":as_of.isoformat(),"verified_at":datetime.now(timezone.utc).isoformat(),
        "limitation":"Exact source text verified; substantive legal relevance and interpretation require human legal review."}

def verify_all(db,citations,as_of,language,*,allowed_chunks=None):
    if not isinstance(citations,list) or len(citations)>10: raise ValueError("Citation count bound")
    if not citations: return {"status":"abstain_no_citations","citations":[]}
    results=[]
    seen=set()
    for raw in citations:
        item=raw if isinstance(raw,Citation) else Citation.model_validate(raw)
        key=(item.chunk_id,item.start,item.end)
        if key in seen or (allowed_chunks is not None and item.chunk_id not in allowed_chunks):
            return {"status":"abstain_unretrieved_or_duplicate_citation","citations":[]}
        seen.add(key)
        result=verify(db,item,as_of,language)
        if not result["verified"]:
            return {"status":"abstain_"+result["reason"],"citations":[]}
        results.append(result)
    return {"status":"verified_passages_only","citations":results}

def candidate_citations(db,retrieval,as_of,language):
    # Entire exact chunks remain quotations. No generated legal interpretations.
    candidates=retrieval["items"]
    if not candidates: return {"status":"abstain_no_applicable_source","citations":[]}
    # Different editions of the same source are not silently reconciled.
    versions={}
    for row in candidates:
        k=row["canonical_url"]
        versions.setdefault(k,set()).add(row["version_id"])
    if any(len(v)>1 for v in versions.values()):
        return {"status":"abstain_conflicting_versions","citations":[]}
    citations=[Citation(chunk_id=r["id"],version_id=r["version_id"],body_hash=r["body_hash"],
        start=0,end=len(r["body"]),quote=r["body"]) for r in candidates]
    return verify_all(db,citations,as_of,language,allowed_chunks={r["id"] for r in candidates})
