import os
import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from app import ops
from app.config import get_settings
from app.db import get_engine

def test_redacted_bounded_api_latency():
    with ops.LOCK:ops.SAMPLES.clear()
    for i in range(1,101):ops.api_record(i,503 if i==100 else 200)
    s=ops.api_snapshot()
    assert s["count"]==100 and s["p95_ms"]==95 and s["server_errors"]==1
    assert not any(k in s for k in ("url","request","workspace_id"))
    with ops.LOCK:ops.SAMPLES.clear()

@pytest.mark.skipif(os.getenv("SAFESPHERE_RUN_DB_TESTS")!="1",reason="Disposable PostgreSQL required")
def test_operator_sample_and_heartbeat(monkeypatch):
    s=get_settings().model_copy(update={"ops_enabled":True,"ai_reports_enabled":True})
    engine=get_engine()
    monkeypatch.setattr(ops,"LAST",{})
    ops.heartbeat(engine,s,"a4")
    result=ops.collect(engine,s)
    assert result["workers"]["a4"]["healthy"]>=1
    assert "worker_missing_or_error:a4" not in result["alerts"]
    assert set(result["queues"])==set(ops.QUEUES)
    with Session(engine) as db:
        db.execute(text("UPDATE ops_worker_heartbeats SET updated_at=now()-interval '1 day' WHERE instance_id=:id"),{"id":ops.INSTANCE});db.commit()
        result=ops.sample(db,s)
        assert "worker_missing_or_error:a4" in result["alerts"]

def test_metrics_never_available_to_ordinary_session(monkeypatch):
    from fastapi.testclient import TestClient
    from app import main
    s=get_settings().model_copy(update={"ops_enabled":True,"ops_metrics_token":"fixture-operator-token-"+"x"*32})
    monkeypatch.setattr(main,"get_settings",lambda:s)
    with TestClient(main.app) as c:
        assert c.get("/health/latency").status_code==404
        assert c.get("/health/latency",headers={"X-SafeSphere-Ops-Token":"wrong"}).status_code==404
        assert c.get("/health/latency",headers={"X-SafeSphere-Ops-Token":s.ops_metrics_token}).status_code==200
