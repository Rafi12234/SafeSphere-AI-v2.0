from datetime import date,datetime,timezone,timedelta
from uuid import uuid4
import os,pytest
from sqlalchemy.orm import Session
from sqlalchemy import text
from app.db import get_engine
from app.policy_register import SourceInput,register,review
from app.policy_retrieval import chunks,build,activate,search,vector_ready,vector_literal

def test_unicode_exact_spans_and_vector_bounds():
    source="১। পরীক্ষামূলক ধারা\n"+("বাংলা test "*400)+"\n২। পরবর্তী"
    rows=chunks(source)
    assert len(rows)>2
    assert all(source[r["start_offset"]:r["end_offset"]]==r["body"] for r in rows)
    assert rows[-1]["section_label"].startswith("২।")
    with pytest.raises(ValueError): vector_literal([0]*1536)

@pytest.mark.skipif(os.getenv("SAFESPHERE_RUN_DB_TESTS")!="1",reason="Disposable DB only")
def test_approved_fts_and_optional_real_pgvector():
    from urllib.parse import urlsplit
    assert urlsplit(os.environ["DATABASE_URL"]).username=="safesphere_ci"
    token="fixture"+uuid4().hex
    m=SourceInput(source_key=token,canonical_url="https://bdlaws.minlaw.gov.bd/fixture",issuer="Synthetic only",
        kind="statute",title="Fixture",language="bn",effective_from=date(2020,1,1),
        retrieved_at=datetime.now(timezone.utc),rights_basis="Synthetic fixture only",parser_version="fixture")
    document="১। "+token+" বাংলা"
    with Session(get_engine()) as db:
        version=register(db,m,b"synthetic",document.encode())
        with pytest.raises(ValueError): build(db,version)
        review(db,version,"approved","a","b","Synthetic test review")
        use_vector=vector_ready(db)
        vector=[1.0]+[0.0]*1535
        vectors=[{"body_hash":p["body_hash"],"embedding":vector} for p in chunks(document)]
        idx=build(db,version,"fixture-v1" if use_vector else "none",vectors if use_vector else None)
        assert not search(db,token,date.today())["items"]
        activate(db,idx,"fixture reviewer")
        result=search(db,token,date.today(),embedding=vector if use_vector else None,embedding_revision="fixture-v1" if use_vector else None)
        assert result["items"][0]["body"]==document
        assert result["mode"]==("hybrid" if use_vector else "lexical_only")
        assert not search(db,token,date(2019,1,1))["items"]
        review(db,version,"withdrawn","a","b","Synthetic withdrawal")
        assert not search(db,token,date.today())["items"]
