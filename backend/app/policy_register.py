"""Operator-only official-source registration; explicit rights and independent review attestations.

Import reviewed local UTF-8 transcription, never fetch arbitrary URLs. Original
bytes are retained by the authorized operator; source hash binds those bytes.
Reviewer attestations are not proof of legal review or authority.
"""
import argparse,json,re
from datetime import date,datetime,timezone,timedelta
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID
from pydantic import BaseModel,ConfigDict,Field,model_validator
from typing import Literal
from sqlalchemy import text

HOSTS={"bdlaws.minlaw.gov.bd","www.dpp.gov.bd","dpp.gov.bd","www.police.gov.bd","police.gov.bd","gd.police.gov.bd","ictd.gov.bd","www.ictd.gov.bd","ncsa.gov.bd","www.ncsa.gov.bd"}
def official_url(value):
    p=urlsplit(value)
    if p.scheme!="https" or p.hostname not in HOSTS or p.username or p.password or p.port not in (None,443) or p.fragment:
        raise ValueError("Official HTTPS origin required")
    return value

class SourceInput(BaseModel):
    model_config=ConfigDict(extra="forbid")
    source_key:str=Field(pattern=r"^[a-z0-9_-]{1,100}$")
    canonical_url:str=Field(max_length=2048)
    issuer:str=Field(min_length=1,max_length=200)
    kind:Literal["statute","amendment","official_guidance","intake"]
    title:str=Field(min_length=1,max_length=300)
    language:Literal["bn","en"]
    published_on:date|None=None
    effective_from:date
    effective_until:date|None=None
    retrieved_at:datetime
    rights_basis:str=Field(min_length=10,max_length=2000)
    parser_version:str=Field(min_length=1,max_length=100)
    supersedes_id:UUID|None=None
    @model_validator(mode="after")
    def dates(self):
        official_url(self.canonical_url)
        if self.retrieved_at.tzinfo is None or self.retrieved_at>datetime.now(timezone.utc):
            raise ValueError("Real retrieval timestamp required")
        if self.effective_until and self.effective_until<=self.effective_from:
            raise ValueError("Invalid effective period")
        return self

def register(db,meta,original,document):
    if not 0<len(original)<=32*1024*1024 or not 0<len(document)<=4000000:
        raise ValueError("Source size bound")
    decoded=document.decode("utf-8",errors="strict")
    if not decoded.strip() or "\x00" in decoded: raise ValueError("Invalid text")
    p=meta.model_dump()
    db.execute(text("""INSERT INTO policy_sources(source_key,canonical_url,issuer,jurisdiction,kind)
        VALUES(:source_key,:canonical_url,:issuer,'BD',:kind) ON CONFLICT(source_key) DO NOTHING"""),p)
    source=db.execute(text("SELECT * FROM policy_sources WHERE source_key=:source_key FOR UPDATE"),p).mappings().one()
    if any(source[k]!=p[k] for k in ("canonical_url","issuer","kind")): raise ValueError("Source identity changed")
    if meta.supersedes_id and not db.execute(text("SELECT EXISTS(SELECT 1 FROM policy_source_versions WHERE id=:id AND source_id=:s)"),
        {"id":meta.supersedes_id,"s":source["id"]}).scalar_one(): raise ValueError("Wrong superseded source")
    ident=db.execute(text("""INSERT INTO policy_source_versions(source_id,title,language,published_on,effective_from,effective_until,
        retrieved_at,source_sha256,rights_basis,document_text,document_sha256,parser_version,supersedes_id)
        VALUES(:s,:title,:language,:published_on,:effective_from,:effective_until,:retrieved_at,:raw,:rights_basis,
        :body,:hash,:parser_version,:supersedes_id) RETURNING id"""),{**p,"s":source["id"],"raw":sha256(original).hexdigest(),
        "body":decoded,"hash":sha256(document).hexdigest()}).scalar_one()
    db.commit()
    return ident

def review(db,ident,action,reviewer,second,reason,days=30):
    reviewer=reviewer.strip().casefold();second=second.strip().casefold();reason=reason.strip()
    if not reviewer or not second or reviewer==second or not 10<=len(reason)<=2000 or not 1<=days<=90:
        raise ValueError("Independent review attestations and rights/effective-date verification required")
    row=db.execute(text("SELECT * FROM policy_source_versions WHERE id=:id FOR UPDATE"),{"id":ident}).mappings().one_or_none()
    if not row: raise ValueError("Unknown version")
    current=row["status"]
    if action not in ("approved","refreshed","withdrawn","superseded") or (action=="approved" and current!="draft") or (action!="approved" and current!="approved"):
        raise ValueError("Invalid source lifecycle")
    if sha256(row["document_text"].encode()).hexdigest()!=row["document_sha256"]: raise ValueError("Source integrity")
    now=datetime.now(timezone.utc)
    if action in ("approved","refreshed"):
        db.execute(text("SELECT id FROM policy_sources WHERE id=:s FOR UPDATE"),{"s":row["source_id"]})
        # Overlapping approved effective intervals are never silently selected.
        conflict=db.execute(text("""SELECT EXISTS(SELECT 1 FROM policy_source_versions WHERE source_id=:s
            AND id<>:id AND status='approved' AND language=:lang
            AND daterange(effective_from,effective_until,'[)') && daterange(CAST(:start AS date),CAST(:end AS date),'[)'))"""),
            {"s":row["source_id"],"id":ident,"lang":row["language"],"start":row["effective_from"],"end":row["effective_until"]}).scalar_one()
        if conflict: raise ValueError("Resolve overlapping source versions first")
    status="approved" if action in ("approved","refreshed") else action
    p={"id":ident,"status":status,"a":reviewer,"b":second,"reason":reason,"now":now,"fresh":now+timedelta(days=days),"action":action}
    db.execute(text("""UPDATE policy_source_versions SET status=:status,reviewed_by=:a,second_reviewer=:b,
        reviewed_at=:now,fresh_until=:fresh,review_reason=:reason WHERE id=:id"""),p)
    db.execute(text("INSERT INTO policy_review_events(version_id,action,reviewer,second_reviewer,reason) VALUES(:id,:action,:a,:b,:reason)"),p)
    db.commit()

def main():
    from .db import get_engine
    from sqlalchemy.orm import Session
    p=argparse.ArgumentParser(description=__doc__)
    sub=p.add_subparsers(dest="command",required=True)
    a=sub.add_parser("register");a.add_argument("--metadata",type=Path,required=True);a.add_argument("--original",type=Path,required=True);a.add_argument("--text",type=Path,required=True)
    b=sub.add_parser("review");b.add_argument("--version",type=UUID,required=True);b.add_argument("--action",choices=["approved","refreshed","withdrawn","superseded"],required=True)
    b.add_argument("--reviewer",required=True);b.add_argument("--second-reviewer",required=True);b.add_argument("--reason",required=True);b.add_argument("--fresh-days",type=int,default=30);b.add_argument("--confirm",action="store_true")
    args=p.parse_args()
    with Session(get_engine()) as db:
        if args.command=="register":
            if args.original.stat().st_size>32*1024*1024 or args.text.stat().st_size>4000000: p.error("File exceeds bound")
            print(register(db,SourceInput.model_validate_json(args.metadata.read_bytes()),args.original.read_bytes(),args.text.read_bytes()))
        else:
            if not args.confirm: p.error("Explicit review confirmation required")
            review(db,args.version,args.action,args.reviewer,args.second_reviewer,args.reason,args.fresh_days)
if __name__=="__main__": main()
