"""Public policy-only exact-span indexing and bounded hybrid retrieval.

Operator-imported embeddings must come from the same reviewed model revision
as the query vector. No fabricated embeddings, private comments in the shared
index, or implicit external model calls. FTS-only mode is explicitly labelled.
"""
from datetime import date
from hashlib import sha256
import argparse,json,math,re
from pathlib import Path
from uuid import UUID
from sqlalchemy import text
from .ai_results import digest
PARSER="section-lines-v1"
MAX_CHUNKS=10000
DIM=1536
# Preserve original Unicode and code-point offsets, including Bengali digits.
HEADING=re.compile(r"(?m)^(?:[ \t]*(?:section\s+)?[0-9০-৯]{1,4}[A-Za-zক-হ]?[.।)]\s+|[ \t]*(?:ধারা|Section)\s+[0-9০-৯]{1,4}[^\n]{0,100})",re.I)
def hash_text(s): return sha256(s.encode("utf-8")).hexdigest()

def chunks(document):
    if not isinstance(document,str) or not 0<len(document.encode())<=4000000:
        raise ValueError("Document bound")
    marks=[(m.start(),m.group().strip()[:120]) for m in HEADING.finditer(document)]
    if not marks or marks[0][0]!=0: marks.insert(0,(0,"Unnumbered source text"))
    out=[]
    for i,(start,label) in enumerate(marks):
        end=marks[i+1][0] if i+1<len(marks) else len(document)
        while start<end:
            stop=min(start+1500,end)
            if stop<end:
                space=max(document.rfind("\n",start+750,stop),document.rfind(" ",start+750,stop))
                if space>start: stop=space+1
            body=document[start:stop]
            if body.strip():
                out.append({"ordinal":len(out),"section_label":label,"page_label":None,"start_offset":start,
                    "end_offset":stop,"body":body,"body_hash":hash_text(body)})
            start=stop
            if len(out)>MAX_CHUNKS: raise ValueError("Chunk count bound")
    if not out: raise ValueError("No nonempty chunks")
    return out

def vector_ready(db):
    return bool(db.execute(text("SELECT to_regclass('policy_chunk_vectors') IS NOT NULL")).scalar_one())
def vector_literal(values):
    if not isinstance(values,list) or len(values)!=DIM or any(type(x) not in (int,float) or not math.isfinite(x) or abs(x)>1000 for x in values):
        raise ValueError("Invalid reviewed vector dimensions")
    if sum(x*x for x in values)<=0: raise ValueError("Zero vector")
    return "["+",".join(format(x,".9g") for x in values)+"]"

def build(db,version,embedding_revision="none",vectors=None):
    row=db.execute(text("SELECT document_text,document_sha256,status FROM policy_source_versions WHERE id=:v FOR SHARE"),{"v":version}).mappings().one_or_none()
    if not row or row["status"]!="approved" or hash_text(row["document_text"])!=row["document_sha256"]:
        raise ValueError("Reviewed intact source required")
    parts=chunks(row["document_text"])
    if embedding_revision=="none":
        if vectors is not None: raise ValueError("Unexpected embeddings")
    elif not re.fullmatch(r"[A-Za-z0-9._:-]{1,150}",embedding_revision) or not vector_ready(db) or not isinstance(vectors,list) or len(vectors)!=len(parts):
        raise ValueError("pgvector and exact reviewed embedding manifest required")
    literals=[]
    if vectors is not None:
        for part,vector in zip(parts,vectors):
            if set(vector)!={"body_hash","embedding"} or vector["body_hash"]!=part["body_hash"]: raise ValueError("Embedding source mismatch")
            literals.append(vector_literal(vector["embedding"]))
    manifest=digest([PARSER,row["document_sha256"],embedding_revision,parts,literals])
    index=db.execute(text("""INSERT INTO policy_indexes(version_id,parser_key,embedding_revision,chunk_count,manifest_hash)
        VALUES(:v,:parser,:revision,:n,:hash) RETURNING id"""),{"v":version,"parser":PARSER,"revision":embedding_revision,"n":len(parts),"hash":manifest}).scalar_one()
    for i,part in enumerate(parts):
        ident=db.execute(text("""INSERT INTO policy_chunks(index_id,version_id,ordinal,section_label,page_label,start_offset,end_offset,body,body_hash)
            VALUES(:index,:version,:ordinal,:section_label,:page_label,:start_offset,:end_offset,:body,:body_hash) RETURNING id"""),
            {**part,"index":index,"version":version}).scalar_one()
        if literals:
            db.execute(text("INSERT INTO policy_chunk_vectors(chunk_id,index_id,embedding) VALUES(:id,:index,CAST(:vector AS vector))"),
                {"id":ident,"index":index,"vector":literals[i]})
    db.commit()
    return index

def activate(db,index,reviewer):
    reviewer=reviewer.strip()
    if not reviewer or len(reviewer)>100: raise ValueError("Index reviewer required")
    row=db.execute(text("""SELECT i.*,v.status AS source_status,v.document_text,v.document_sha256,v.fresh_until
        FROM policy_indexes i JOIN policy_source_versions v ON v.id=i.version_id WHERE i.id=:id FOR UPDATE OF i,v"""),{"id":index}).mappings().one_or_none()
    if not row or row["status"]!="draft" or row["source_status"]!="approved":
        raise ValueError("Approved source and draft index required")
    parts=[dict(r) for r in db.execute(text("""SELECT ordinal,section_label,page_label,start_offset,end_offset,body,body_hash
        FROM policy_chunks WHERE index_id=:id ORDER BY ordinal"""),{"id":index}).mappings()]
    if parts!=chunks(row["document_text"]) or len(parts)!=row["chunk_count"] or hash_text(row["document_text"])!=row["document_sha256"]:
        raise ValueError("Exact-span index integrity mismatch")
    if row["embedding_revision"]!="none":
        if not vector_ready(db) or db.execute(text("SELECT count(*) FROM policy_chunk_vectors WHERE index_id=:id"),{"id":index}).scalar_one()!=len(parts):
            raise ValueError("Incomplete vector index")
    db.execute(text("UPDATE policy_indexes SET status='withdrawn' WHERE version_id=:v AND status='ready'"),{"v":row["version_id"]})
    db.execute(text("UPDATE policy_indexes SET status='ready',reviewed_at=now(),reviewed_by=:reviewer WHERE id=:id"),{"id":index,"reviewer":reviewer})
    db.commit()

APPLICABLE="""v.status='approved' AND v.fresh_until>now() AND i.status='ready'
    AND s.jurisdiction='BD' AND v.language=:lang AND v.effective_from<=:asof
    AND (v.effective_until IS NULL OR v.effective_until>:asof)
    AND (v.published_on IS NULL OR v.published_on<=:asof)"""
SELECT="""SELECT ch.id,ch.body,ch.body_hash,ch.section_label,ch.page_label,ch.start_offset,ch.end_offset,
    v.id AS version_id,v.title,v.language,v.document_sha256,v.effective_from,v.effective_until,v.fresh_until,
    s.issuer,s.canonical_url,s.kind,i.id AS index_id"""
JOIN=""" FROM policy_chunks ch JOIN policy_indexes i ON i.id=ch.index_id
    JOIN policy_source_versions v ON v.id=i.version_id JOIN policy_sources s ON s.id=v.source_id """
def search(db,query,as_of,language="bn",limit=8,*,embedding=None,embedding_revision=None):
    if not isinstance(query,str) or not 1<=len(query.strip())<=300 or language not in ("bn","en") or not 1<=limit<=10 or not isinstance(as_of,date) or as_of>date.today():
        raise ValueError("Bounded legal query and incident date required")
    # Untrusted input becomes plain terms; no query operators or SQL interpolation.
    params={"q":query,"asof":as_of,"lang":language,"n":min(40,limit*4)}
    lexical=db.execute(text(SELECT+",ts_rank_cd(ch.search_terms,plainto_tsquery('simple',:q)) AS score"+JOIN+
        " WHERE "+APPLICABLE+" AND ch.search_terms @@ plainto_tsquery('simple',:q) ORDER BY score DESC,ch.id LIMIT :n"),params).mappings().all()
    semantic=[]
    mode="lexical_only"
    if embedding is not None:
        if not embedding_revision or not vector_ready(db): raise ValueError("Reviewed vector query unavailable")
        params.update(vector=vector_literal(embedding),revision=embedding_revision)
        semantic=db.execute(text(SELECT+",vec.embedding <=> CAST(:vector AS vector) AS distance"+JOIN+
            " JOIN policy_chunk_vectors vec ON vec.chunk_id=ch.id AND vec.index_id=i.id WHERE "+APPLICABLE+
            " AND i.embedding_revision=:revision ORDER BY distance,ch.id LIMIT :n"),params).mappings().all()
        mode="hybrid" if semantic else "lexical_only_no_matching_vectors"
    ranks={};records={}
    for result in (lexical,semantic):
        for rank,row in enumerate(result,1):
            ident=row["id"];records[ident]={k:v for k,v in row.items() if k not in ("score","distance")}
            ranks[ident]=ranks.get(ident,0)+1/(60+rank)
    ids=sorted(ranks,key=lambda k:(-ranks[k],str(k)))[:limit]
    return {"mode":mode,"as_of":as_of.isoformat(),"items":[records[i] for i in ids],
        "status":"candidates_only" if ids else "abstain_no_applicable_source"}

def main():
    from .db import get_engine
    from sqlalchemy.orm import Session
    p=argparse.ArgumentParser(description=__doc__);sub=p.add_subparsers(dest="action",required=True)
    b=sub.add_parser("build");b.add_argument("--version",type=UUID,required=True);b.add_argument("--embedding-revision",default="none");b.add_argument("--vectors",type=Path)
    a=sub.add_parser("activate");a.add_argument("--index",type=UUID,required=True);a.add_argument("--reviewer",required=True);a.add_argument("--confirm",action="store_true")
    args=p.parse_args()
    with Session(get_engine()) as db:
        if args.action=="build":
            if args.vectors and args.vectors.stat().st_size>128*1024*1024: p.error("Embedding manifest too large")
            print(build(db,args.version,args.embedding_revision,json.loads(args.vectors.read_text()) if args.vectors else None))
        elif args.confirm: activate(db,args.index,args.reviewer)
        else: p.error("Explicit index review confirmation required")
if __name__=="__main__":main()
