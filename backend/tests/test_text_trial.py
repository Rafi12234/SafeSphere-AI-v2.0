"""Exercise the same saved-comment -> A1 -> A3 -> A4 path used by the local UI."""
from hashlib import sha256
from io import BytesIO
import json
import os
from types import SimpleNamespace
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import text
from sqlalchemy.orm import Session

from app import (a4_reports, ai_incidents, analysis_api, evidence_api, gemini_free_provider,
                 hackathon_report_worker, hackathon_scheduler, incidents_api, ingestion,
                 ingestion_worker, real_run, reports_api)
from app.config import Settings, apply_profile
from app.db import get_engine
from app.media_storage import PrivateStorage, StorageError, storage_key, storage_configured
from test_a1_provider import result
from test_ingestion_integration import account, fixture_page, ORIGIN


def profile(**kwargs):
    values = dict(safesphere_profile="hackathon", ai_real_provider="gemini_free",
                  gemini_free_real_content_enabled=True, gemini_free_text_only=True,
                  gemini_free_project_confirmed=True, ai_a1_data_transfer_approved=True,
                  gemini_api_key="A"*32, gemini_model="gemini-test", gemini_expected_model_version="gemini-test-001",
                  facebook_token_encryption_key=Fernet.generate_key().decode(),
                  jwt_secret="x"*32, database_url="postgresql://fixture")
    return apply_profile(Settings(_env_file=None, **{**values, **kwargs}))


def test_text_profile_is_explicit_and_has_no_media_or_mail(monkeypatch,tmp_path):
    for flag in ("gemini_free_project_confirmed","ai_a1_data_transfer_approved","gemini_free_real_content_enabled"):
        with pytest.raises(RuntimeError):
            profile(**{flag:False})
    s = profile(ai_a2_decoder_isolation_approved=True, smtp_email="trial@example.org")
    assert real_run.configured(s) and not s.ai_a2_enabled and not s.ai_a2_decoder_isolation_approved
    assert not storage_configured(s) and not s.smtp_email
    assert real_run.enabled_stages(s)==("text",)
    with pytest.raises(ValueError,match="Media"):
        gemini_free_provider.run(object(),s,{"model":s.gemini_model,"input":[{},{"content":[]}]},
            SimpleNamespace(provider="gemini_free",revision=s.gemini_expected_model_version),uuid4())
    monkeypatch.setenv("HOME",str(tmp_path))
    store=PrivateStorage(s)
    raw=b"%PDF-1.7\nfixture"
    h=sha256(raw).hexdigest()
    key=storage_key(s,a4_reports.report_key(uuid4(),uuid4(),uuid4(),h))
    for _ in range(2):
        store.put_verified(key,BytesIO(raw),h,len(raw),"application/pdf")
    assert a4_reports.read_pdf(store,key,h,len(raw))==raw
    with pytest.raises(StorageError):
        store.open_verified(key.replace("workspaces",".."),h,len(raw),"application/pdf")
    file,=store.root.glob("*.pdf")
    assert not (file.stat().st_mode & 0o077)
    file.write_bytes(b"tampered")
    with pytest.raises(StorageError):
        a4_reports.read_pdf(store,key,h,len(raw))
    file.unlink()
    file.symlink_to(tmp_path/"missing")
    with pytest.raises(StorageError):
        a4_reports.read_pdf(store,key,h,len(raw))


@pytest.mark.parametrize(("status","reason"),[
    (400,"schema"), (401,"key"), (403,"access"), (404,"model"), (429,"quota"), (503,None),
])
def test_only_confirmed_rejections_can_release_free_dispatch(status,reason,monkeypatch):
    from app import gemini_project_scheduler
    monkeypatch.setattr(gemini_project_scheduler,"claim_project",lambda *a:("single-project","A"*32))
    monkeypatch.setattr(gemini_project_scheduler,"release_project",lambda *a:None)
    monkeypatch.setattr(gemini_project_scheduler,"cool_project",lambda *a:None)
    monkeypatch.setattr(gemini_project_scheduler,"disable_project",lambda *a:None)
    s = profile()
    data = {"comment_id":str(uuid4()),"content_version":1,"text":"Reviewed comment"}
    body = {"model":s.gemini_model, "tools":[], "store":False, "stream":False, "max_output_tokens":1024,
            "input":[{"role":"system","content":"Classify"},{"role":"user","content":json.dumps(data)}],
            "text":{"format":{"schema":{"type":"object"}}}}
    approval = SimpleNamespace(provider="gemini_free", revision=s.gemini_expected_model_version)
    requests = []
    def send(req):
        requests.append(req)
        return httpx.Response(status, json={"error":{"message":"never echo provider details"}})
    with pytest.raises(ValueError) as exc:
        gemini_free_provider.run(object(),s,body,approval,uuid4(),client_factory=lambda:httpx.Client(transport=httpx.MockTransport(send)))
    assert len(requests)==1 and "never echo" not in str(exc.value)
    if reason is None:
        assert not isinstance(exc.value,gemini_free_provider.Rejected)
    else:
        assert isinstance(exc.value,gemini_free_provider.Rejected) and reason in str(exc.value)
        assert exc.value.delay==(60 if status==429 else 0)


@pytest.mark.skipif(os.getenv("SAFESPHERE_RUN_DB_TESTS")!="1",reason="Disposable PostgreSQL required")
def test_selective_trial_through_private_pdf(monkeypatch,tmp_path):
    url=urlsplit(os.environ["DATABASE_URL"])
    assert url.hostname in ("localhost","127.0.0.1") and url.username=="safesphere_ci"
    monkeypatch.setenv("HOME",str(tmp_path))
    s = profile()
    for module in (ingestion,analysis_api,incidents_api,evidence_api,reports_api):
        monkeypatch.setattr(module,"get_settings",lambda:s)
    engine=get_engine()
    client,w=account()
    other,_=account()
    c,p=fixture_page(w,s)
    headers={"Origin":ORIGIN}
    with Session(engine) as db:
        db.execute(text("UPDATE social_connections SET retention_days=7 WHERE id=:c"),{"c":c})
        db.commit()
    try:
        comments=[
            {"id":"c1","message":"Rude words","author_name":"Hidden Author"},
            {"id":"c2","message":"Unselected text"},
            {"id":"c3","message":"Mixed content","attachment":{"media_type":"image","provider_type":"photo"}},
            {"id":"c4","message":"Private user@example.org"},
        ]
        monkeypatch.setattr(ingestion_worker,"fetch_comment_batch",lambda *a,**kw:{"comments":comments,"next_cursor":None})
        assert client.post("/ingestion/jobs",json={"post_ids":[str(p)]},headers=headers).status_code==202
        assert ingestion_worker.process_one_page(engine,s,workspace_id=w)
        saved=client.get(f"/ingestion/posts/{p}/comments").json()["comments"]
        choices={r["provider_comment_id"]:{"comment_id":r["id"],"content_version":r["content_version"]} for r in saved}
        root=f"/analysis/posts/{p}"
        ready=client.get(root+"/readiness").json()
        assert ready["ready"] and ready["text_only"] and not ready["monitor_available"]
        payload={"cap_usd":"0","free_content_confirmed":True}
        def start(selection):
            return client.post(root+"/start",json={**payload,"selection":selection},headers=headers)
        item=choices["c1"]
        assert client.post(root+"/start",json=payload,headers=headers).status_code==409
        for bad in ([choices["c3"]],[choices["c4"]],[item,item],[dict(item,content_version=2)],[dict(item,comment_id=str(uuid4()))]):
            assert start(bad).status_code==409
        created=start([item])
        assert created.status_code==202,created.text
        job=UUID(created.json()["job_id"])
        assert start([item]).json()==created.json()
        assert start([choices["c2"]]).status_code==409
        run=f"/analysis/runs/{job}"
        assert real_run.process_one(engine,s,w,job,"history")=="fetched"
        assert real_run.process_one(engine,s,w,job,"image")=="disabled"
        sent=[]
        def handler(req):
            sent.append(req)
            raw=req.content.decode()
            assert all(v not in raw for v in ["Hidden Author","Mixed content","Unselected text","Safe CI post",item["comment_id"]])
            data=json.loads(json.loads(raw)["contents"][0]["parts"][0]["text"])
            assert data["text"]=="Rude words"
            if len(sent)==1:
                return httpx.Response(429,headers={"Retry-After":"95"})
            value=result(SimpleNamespace(**data))
            value.update(language="en",primary_label="harassment",labels=["harassment"],severity="medium",
                         speech_context="direct_abuse",requires_review=True,
                         evidence_spans=[{"start":0,"end":4,"quote":"Rude"}])
            return httpx.Response(200,json={"modelVersion":s.gemini_expected_model_version,"responseId":str(uuid4()),
                "usageMetadata":{"promptTokenCount":100,"candidatesTokenCount":20,"totalTokenCount":120},
                "candidates":[{"finishReason":"STOP","content":{"parts":[{"text":json.dumps(value)}]}}]})
        def classify(handler):
            return real_run.process_one(engine,s,w,job,"text",client_factory=lambda:httpx.Client(transport=httpx.MockTransport(handler)))
        assert classify(handler)=="rejected"
        from app.gemini_project_scheduler import project_pool_status
        assert project_pool_status(engine,s)["available"]==0
        assert "cooldown" in client.get(run).json()["free_hold"]
        assert classify(handler)=="idle" and len(sent)==1
        with Session(engine) as db:
            assert db.execute(text("""UPDATE processing_tasks SET available_at=now()
                WHERE workspace_id=:w AND status='retry' AND available_at>now()+interval '70 seconds'"""),{"w":w}).rowcount==1
            db.execute(text("""UPDATE gemini_project_quota SET cooldown_until=now(),
                last_started_at=now()-interval '10 seconds' WHERE project_id='single-project'"""))
            db.commit()
        assert classify(handler)=="completed" and len(sent)==2
        assert client.get(run+"/comments/"+choices["c2"]["comment_id"]).json()["outcome"]=="excluded"
        assert client.get(run+"/comments/"+item["comment_id"]).json()["outcome"]=="analyzed"
        assert ai_incidents.process_one(engine,workspace_id=w)
        assert client.get("/incidents").json()["groups"][0]["category"]=="harassment"
        assert hackathon_report_worker.process_one(engine,s,workspace=w)=="queued"
        assert hackathon_report_worker.process_one(engine,s,workspace=w)=="done"
        assert a4_reports.process_one(engine,s,w)=="ready"
        status=client.get(run).json()["draft_reports"]
        assert status["state"]=="review_ready" and status["ready"]==1
        path="/evidence-cases/"+status["cases"][0]["case_id"]+"/reports"
        version=client.get(path).json()["versions"][0]
        assert version["status"]=="pending_review"
        path+="/"+version["id"]
        manifest=client.get(path).json()["manifest"]
        assert len(manifest["evidence"])==1 and "Unselected text" not in json.dumps(manifest)
        pdf=client.get(path+"/pdf")
        assert pdf.status_code==200 and pdf.content.startswith(b"%PDF-")
        assert sha256(pdf.content).hexdigest()==version["document_sha256"]
        assert other.get(path+"/pdf").status_code in (403,404)

        # A separate safe selection must neither generate a draft nor retire c1.
        job=UUID(start([choices["c2"]]).json()["job_id"])
        assert real_run.process_one(engine,s,w,job,"history")=="fetched"
        with Session(engine) as db:
            db.execute(text("""UPDATE gemini_project_quota SET last_started_at=now()-interval '10 seconds'
                WHERE project_id='single-project'"""))
            db.commit()
        def safe_handler(req):
            data=json.loads(json.loads(req.content)["contents"][0]["parts"][0]["text"])
            assert data["text"]=="Unselected text"
            return httpx.Response(200,json={"modelVersion":s.gemini_expected_model_version,"responseId":str(uuid4()),
                "usageMetadata":{"promptTokenCount":100,"candidatesTokenCount":20,"totalTokenCount":120},
                "candidates":[{"finishReason":"STOP","content":{"parts":[{"text":json.dumps(result(SimpleNamespace(**data)))}]}}]})
        assert classify(safe_handler)=="completed"
        assert ai_incidents.process_one(engine,workspace_id=w)
        assert hackathon_report_worker.process_one(engine,s,workspace=w)=="done"
        assert client.get(f"/analysis/runs/{job}").json()["draft_reports"]["state"]=="no_incident_drafts"
        assert client.get("/incidents").json()["groups"][0]["category"]=="harassment"
        assert client.get(path+"/pdf").content==pdf.content
    finally:
        client.close()
        other.close()
