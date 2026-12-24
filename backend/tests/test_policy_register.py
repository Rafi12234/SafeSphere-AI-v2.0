import pytest,os
from datetime import datetime,timezone,date
from uuid import uuid4
from sqlalchemy.orm import Session
from sqlalchemy import text
from app.policy_register import SourceInput,official_url,register,review
from app.db import get_engine

def test_official_origins():
    assert official_url("https://bdlaws.minlaw.gov.bd/act-print-1710.html")
    for url in ("http://bdlaws.minlaw.gov.bd","https://bdlaws.minlaw.gov.bd.evil.test","https://evil@bdlaws.minlaw.gov.bd"):
        with pytest.raises(ValueError): official_url(url)

@pytest.mark.skipif(os.getenv("SAFESPHERE_RUN_DB_TESTS")!="1",reason="Disposable DB required")
def test_reviewed_source_lifecycle():
    from urllib.parse import urlsplit
    assert urlsplit(os.environ["DATABASE_URL"]).username=="safesphere_ci"
    m=SourceInput(source_key="fixture-"+uuid4().hex,canonical_url="https://bdlaws.minlaw.gov.bd/fixture",
        issuer="Synthetic fixture",kind="statute",title="Synthetic only",language="bn",effective_from=date(2026,1,1),
        retrieved_at=datetime.now(timezone.utc),rights_basis="Synthetic test only; not official law",parser_version="fixture")
    with Session(get_engine()) as db:
        ident=register(db,m,b"fixture", "পরীক্ষা synthetic".encode())
        assert db.execute(text("SELECT status FROM policy_source_versions WHERE id=:id"),{"id":ident}).scalar_one()=="draft"
        with pytest.raises(ValueError): review(db,ident,"approved","same","SAME","Synthetic test reason")
        review(db,ident,"approved","fixture-a","fixture-b","Synthetic test approval")
        assert db.execute(text("SELECT status FROM policy_source_versions WHERE id=:id"),{"id":ident}).scalar_one()=="approved"
        review(db,ident,"withdrawn","fixture-a","fixture-b","Synthetic withdrawal")
        assert db.execute(text("SELECT status FROM policy_source_versions WHERE id=:id"),{"id":ident}).scalar_one()=="withdrawn"
