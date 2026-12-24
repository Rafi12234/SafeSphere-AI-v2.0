"""SS-038: aggregate, multi-tenant stored-data scale test; no provider calls.

Default smoke 10 x 1000; explicit --full seeds 10 x 1M into disposable DB.
Uses real API auth, scoped pages, statistics and idempotent enqueue.
"""
import argparse,json,os,platform,time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
from uuid import UUID,uuid4
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from app import ingestion
from app.config import get_settings
from app.db import get_engine
from app.facebook_service import encrypt_page_token
from app.main import app
from app.models import SocialConnection,SocialPost
from .scale_baseline import guard,seed,percentile,ORIGIN

TENANTS=10
def setup(engine,settings,index):
    client=TestClient(app,base_url=ORIGIN)
    response=client.post("/auth/register",headers={"Origin":ORIGIN},json={"email":f"aggregate-{index}-{uuid4().hex}@example.org",
        "password":"synthetic-aggregate-password","display_name":"Synthetic aggregate"})
    assert response.status_code==201
    w=UUID(response.json()["workspace_id"]);c,p=uuid4(),uuid4()
    with Session(engine) as db:
        db.add(SocialConnection(id=c,workspace_id=w,provider="facebook",provider_account_id=str(123456000+index),
          display_name="Synthetic Page",status="connected",is_demo=False,encrypted_token=encrypt_page_token("synthetic-only",settings),
          granted_scopes=["pages_show_list","pages_read_engagement","pages_read_user_content"],capabilities={"selected":True}))
        db.add(SocialPost(id=p,workspace_id=w,connection_id=c,provider_post_id=f"{123456000+index}_789012",caption="Synthetic post",is_demo=False))
        db.commit()
    return client,{"w":w,"c":c,"p":p}
def summarize(values):
    return {"samples":len(values),"p50_ms":percentile(values,.5),"p95_ms":percentile(values,.95),"p99_ms":percentile(values,.99)}
def run(full=False):
    guard()
    if full and os.getenv("SAFESPHERE_ALLOW_10M")!="1":raise SystemExit("Explicit isolated 10M acknowledgement required")
    per_tenant=1_000_000 if full else 1_000
    engine=get_engine()
    with engine.connect() as db:
        assert db.execute(text("SELECT current_database()")).scalar_one()=="safesphere_bench"
        assert db.execute(text("SELECT count(*) FROM social_comments")).scalar_one()==0
    settings=get_settings().model_copy(update={"comment_ingestion_enabled":True,"facebook_token_encryption_key":Fernet.generate_key().decode(),
        "meta_gateway_enabled":False,"media_storage_enabled":False,"meta_webhook_enabled":False})
    entries=[];metrics={};misses=[]
    report={"kind":"synthetic_aggregate_full" if full else "synthetic_aggregate_smoke","tenant_count":TENANTS,
        "comments_per_tenant":per_tenant,"planned_total":TENANTS*per_tenant,"cpu_count":os.cpu_count(),"platform":platform.platform(),
        "seed_seconds":[],"measurements":metrics,"threshold_misses":misses}
    output=Path("aggregate-report.json")
    def save():output.write_text(json.dumps(report,indent=2,default=str),encoding="utf-8")
    try:
        with patch.object(ingestion,"get_settings",return_value=settings):
            for i in range(TENANTS):
                entry=setup(engine,settings,i);entries.append(entry)
                elapsed=seed(engine,entry[1],0,per_tenant)
                report["seed_seconds"].append(elapsed);save()
                print(f"AGGREGATE_SEED tenant={i+1} rows={per_tenant} elapsed_seconds={elapsed}",flush=True)
            with engine.connect() as db:
                count=db.execute(text("SELECT count(*) FROM social_comments")).scalar_one()
                versioned=db.execute(text("SELECT count(*) FROM comment_versions")).scalar_one()
                outbox=db.execute(text("SELECT count(*) FROM outbox_events")).scalar_one()
                assert count==versioned==outbox==TENANTS*per_tenant
                report["actual_rows"]={"comments":count,"versions":versioned,"outbox":outbox}
                report["db_bytes"]=db.execute(text("SELECT pg_database_size(current_database())")).scalar_one()
                for _,scope in entries:
                    n=db.execute(text("SELECT sum(total) FROM post_statistics WHERE workspace_id=:w AND post_id=:p"),scope).scalar_one()
                    assert n==per_tenant
            def one(kind,index):
                client,scope=entries[index%TENANTS];p=scope["p"]
                other=entries[(index+1)%TENANTS][1]["p"]
                began=time.perf_counter()
                if kind=="page":
                    response=client.get(f"/ingestion/posts/{p}/comments?limit=50")
                    elapsed=(time.perf_counter()-began)*1000
                    assert response.status_code==200
                    data=response.json();assert len(data["comments"])==50 and data["has_more"]
                    assert len(response.content)<512_000
                elif kind=="summary":
                    response=client.get(f"/ingestion/posts/status?post_ids={p}")
                    elapsed=(time.perf_counter()-began)*1000
                    assert response.status_code==200
                    assert response.json()["posts"][0]["progress"]["saved_unique"]==per_tenant
                elif kind=="enqueue":
                    response=client.post("/ingestion/jobs",headers={"Origin":ORIGIN},json={"post_ids":[str(p)]})
                    elapsed=(time.perf_counter()-began)*1000
                    assert response.status_code==202
                    assert len(response.json()["jobs"])==1
                else:
                    response=client.get(f"/ingestion/posts/{other}/comments?limit=50")
                    elapsed=(time.perf_counter()-began)*1000
                    assert response.status_code==404
                return elapsed
            for kind,target in (("page",500),("summary",1000),("enqueue",500),("isolation",None)):
                for concurrency in ((10,50,100) if full else (10,)):
                    samples=concurrency*2
                    with ThreadPoolExecutor(max_workers=concurrency) as pool:
                        results=list(pool.map(lambda i:one(kind,i),range(samples)))
                    row=summarize(results);row["concurrency"]=concurrency
                    metrics[f"{kind}_{concurrency}"]=row
                    # Same acceptance baseline under 10 concurrent clients; ramp
                    # higher concurrency is measured capacity, not a changed SLO.
                    if target and concurrency==10 and row["p95_ms"]>=target:misses.append({"metric":kind,"p95_ms":row["p95_ms"],"target_ms":target})
                    save()
            with engine.connect() as db:
                assert db.execute(text("SELECT count(*) FROM comment_ingestion_jobs WHERE execution_kind='preparation'")).scalar_one()==TENANTS
                assert db.execute(text("SELECT count(*) FROM ai_cost_events")).scalar_one()==0
            report["isolation_passed"]=True;report["duplicate_jobs"]=0;report["provider_calls"]=0;save()
            assert not misses,f"Aggregate acceptance target misses: {misses}"
    finally:
        for client,_ in entries:client.close()
    print("AGGREGATE_COMPLETE "+json.dumps(report,default=str),flush=True)
if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("--full",action="store_true");args=p.parse_args();run(args.full)
