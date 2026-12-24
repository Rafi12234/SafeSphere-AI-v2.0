import os
from uuid import uuid4
import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from app import billing_api
from app.config import get_settings
from app.db import get_engine
from test_ingestion_integration import account,ORIGIN

@pytest.mark.skipif(os.getenv("SAFESPHERE_RUN_DB_TESTS")!="1",reason="Disposable PostgreSQL required")
def test_billing_cap_review_correction_and_isolation(monkeypatch):
    s=get_settings().model_copy(update={"billing_enabled":True});monkeypatch.setattr(billing_api,"get_settings",lambda:s)
    c,w=account();other,ow=account();h={"Origin":ORIGIN}
    try:
        assert c.get("/billing/summary").json()["budget"] is None
        cap={"request_id":str(uuid4()),"password":"safe-test-password-123456","cap_usd":"10","reason":"Fixture cap"}
        assert c.post("/billing/cap",json={**cap,"password":"wrong"},headers=h).status_code==403
        result=c.post("/billing/cap",json=cap,headers=h);assert result.status_code==200,result.text
        assert c.post("/billing/cap",json=cap,headers=h).json()==result.json()
        snap=c.get("/billing/summary").json()
        assert snap["reconciled"] and snap["budget"]["cap_usd"]=="10" and not snap["payment_enabled"]
        assert other.get("/billing/summary").json()["budget"] is None
        review={"request_id":str(uuid4()),"password":cap["password"],"start":"2026-01-01","end":"2027-01-01","provider":"openai","statement_direct_usd":"1.25","statement_sha256":"a"*64,"note":"Synthetic review"}
        recorded=c.post("/billing/reviews",json=review,headers=h);assert recorded.status_code==200,recorded.text
        adjust={"request_id":str(uuid4()),"password":cap["password"],"statement_review_id":recorded.json()["id"],"amount_usd":"1.25","direction":"credit","reason":"Fixture correction"}
        assert other.post("/billing/adjustments",json=adjust,headers=h).status_code==404
        a=c.post("/billing/adjustments",json=adjust,headers=h);assert a.status_code==200,a.text
        assert c.get("/billing/summary").json()["adjustments_usd"]=="-1.25"
        assert c.get("/billing/reviews").json()["statements"][0]["difference_usd"]=="1.25"
        result=c.get("/billing/statement?start=2026-01-01&end=2027-01-01").json()
        assert result["total_due_usd"] is None and result["payment_status"]=="disabled"
        assert c.post("/billing/cap",json={**cap,"request_id":str(uuid4())},headers=h).status_code==429
    finally:c.close();other.close()
