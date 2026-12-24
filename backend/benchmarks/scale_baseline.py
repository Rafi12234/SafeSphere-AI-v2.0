"""SS-047 disposable PostgreSQL benchmark; no real Meta, AI, CDN, or production DB."""
import json
import math
import os
import platform
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit
from uuid import UUID,uuid4
from unittest.mock import patch
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from app import ingestion_worker,ingestion
from app.comment_versions import fingerprint
from app.config import get_settings
from app.db import get_engine
from app.facebook_service import encrypt_page_token
from app.main import app
from app.models import SocialConnection,SocialPost,CommentIngestionJob
from app.run_state import register_synthetic_run
from app.run_orchestrator import process_synthetic_stage

ORIGIN="http://localhost:3000"
TARGETS=(100_000,500_000,1_000_000)
WORKERS=10
SAMPLES=50
SEED_BATCH=5000

def guard():
    u=urlsplit(os.environ.get("DATABASE_URL",""))
    if (os.environ.get("SAFESPHERE_RUN_SCALE_BENCH")!="1" or u.hostname not in ("localhost","127.0.0.1")
        or u.path!="/safesphere_bench" or u.username!="safesphere_bench" or u.scheme!="postgresql+psycopg"):
        raise SystemExit("Refusing benchmark outside isolated local safesphere_bench database")

def seed(engine,scope,previous,target):
    started=time.perf_counter()
    snapshots=[]
    for kind in ("text","image","gif","video","mixed"):
        media_kind="image" if kind=="mixed" else kind
        attachment=None if kind=="text" else {"media_type":media_kind,"provider_type":"synthetic","target_id":None,"resource":None}
        snap={"text":"Synthetic বাংলা comment" if kind in ("text","mixed") else None,
              "content_type":kind,"attachment":attachment,"parent_provider_id":None,"source_status":"available"}
        snapshots.append({"kind":kind,"snapshot":snap,"hash":fingerprint(snap),
            "attachment":None if attachment is None else {"media_type":media_kind,"provider_type":"synthetic"}})
    with engine.connect() as conn:
        for offset in range(previous,target,SEED_BATCH):
            with conn.begin():
                conn.execute(text("""WITH kinds AS (
                  SELECT k->>'kind' AS kind,k->'snapshot' AS snapshot,k->>'hash' AS hash,
                    nullif(k->'attachment','null'::jsonb) AS attachment
                  FROM jsonb_array_elements(CAST(:kinds AS jsonb)) k
                ), added AS (
                  INSERT INTO social_comments(id,workspace_id,connection_id,post_id,provider_comment_id,
                    comment_text,content_type,attachment_metadata,source_status,is_demo,published_at,
                    first_seen_at,last_seen_at,captured_at,current_version,content_hash)
                  SELECT md5(CAST(:prefix AS text)||i::text)::uuid,:w,:c,:p,'bench-'||i,
                    k.snapshot->>'text',k.kind,k.attachment,'available',false,
                    CASE WHEN i%100=0 THEN NULL ELSE timestamptz '2026-01-01 00:00:00+00'+i*interval '1 second' END,
                    now(),now(),now(),1,k.hash
                  FROM generate_series(CAST(:lo AS integer),CAST(:hi AS integer)) i
                  JOIN kinds k ON k.kind=CASE WHEN i%100<80 THEN 'text' WHEN i%100<88 THEN 'image'
                      WHEN i%100<94 THEN 'gif' WHEN i%100<97 THEN 'video' ELSE 'mixed' END
                  RETURNING id,workspace_id,connection_id,post_id,content_hash,content_type
                ), versions AS (
                  INSERT INTO comment_versions(comment_id,version,workspace_id,connection_id,post_id,content_hash,snapshot,observed_at)
                  SELECT a.id,1,a.workspace_id,a.connection_id,a.post_id,a.content_hash,k.snapshot,now()
                  FROM added a JOIN kinds k ON k.kind=a.content_type
                  RETURNING comment_id,version,workspace_id,connection_id,post_id
                )
                INSERT INTO outbox_events(comment_id,content_version,workspace_id,connection_id,post_id,event_type)
                SELECT comment_id,version,workspace_id,connection_id,post_id,'comment.version_available' FROM versions"""),
                {**scope,"prefix":str(scope["p"]),"lo":offset+1,"hi":min(target,offset+SEED_BATCH),"kinds":json.dumps(snapshots,ensure_ascii=False)})
        with conn.begin():
            for table in ("social_comments","comment_versions","outbox_events","post_statistics","analysis_run_current","processing_tasks"):
                conn.execute(text("ANALYZE "+table))
    return round(time.perf_counter()-started,3)

def percentile(values,p):
    return round(sorted(values)[max(0,math.ceil(len(values)*p)-1)],3)

def timed_requests(client,method,path,*,body=None,concurrency=WORKERS,samples=SAMPLES,check=None):
    def one(_):
        started=time.perf_counter()
        response=client.request(method,path,json=body,headers={"Origin":ORIGIN} if method=="POST" else {})
        elapsed=(time.perf_counter()-started)*1000
        if response.status_code not in (200,202):
            raise RuntimeError(f"Unexpected benchmark HTTP {response.status_code}")
        if check:
            check(response.json())
        return elapsed
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        values=list(pool.map(one,range(samples)))
    return {"samples":samples,"concurrency":concurrency,"p50_ms":percentile(values,.5),"p95_ms":percentile(values,.95),"p99_ms":percentile(values,.99),"max_ms":round(max(values),3)}

def plan(engine,scope,*,filtered=False,position=None):
    # Explain the same SQLAlchemy statement the HTTP endpoint executes,
    # including the exact partial-index predicate and cursor semantics.
    criteria=ingestion._timeline_criteria(scope["w"],scope["c"],scope["p"],
                                          "gif" if filtered else "all")
    statement=ingestion._timeline_statement(criteria,position).limit(51)
    sql=str(statement.compile(dialect=engine.dialect,compile_kwargs={"literal_binds":True}))
    with engine.connect() as conn:
        raw=conn.exec_driver_sql("EXPLAIN (ANALYZE,BUFFERS,FORMAT JSON) "+sql).scalar_one()
    root=raw[0]
    nodes=[]
    def walk(node):
        nodes.append({"type":node["Node Type"],"index":node.get("Index Name"),"relation":node.get("Relation Name"),
                      "rows":node.get("Actual Rows"),"shared_read":node.get("Shared Read Blocks")})
        for child in node.get("Plans",[]):
            walk(child)
    walk(root["Plan"])
    expected="ix_comments_post_type_timeline" if filtered else "ix_comments_post_timeline"
    return {"execution_ms":root["Execution Time"],"nodes":nodes,
            "expected_index":expected,"uses_expected_index":any(n["index"]==expected for n in nodes),
            "has_comment_seq_scan":any(n["type"]=="Seq Scan" and n["relation"]=="social_comments" for n in nodes)}


def mock_batch(engine,scope,settings,target):
    with Session(engine) as db:
        job=CommentIngestionJob(workspace_id=scope["w"],connection_id=scope["c"],post_id=scope["p"],
                                status="pending",execution_kind="analysis",sync_mode="history")
        db.add(job);db.flush()
        register_synthetic_run(db,job,configuration_key="d"*64,budget_approved=True)
        jid=job.id;db.commit()
    records=[]
    for i in range(target-99,target+1):
        n=i%100
        record={"id":"bench-"+str(i),"message":"Synthetic edit বাংলা "+str(target)}
        if n>=80:
            record["attachment"]={"media_type":"image" if n<88 or n>=97 else "gif" if n<94 else "video","provider_type":"synthetic"}
        records.append(record)
    started=time.perf_counter()
    with patch.object(ingestion_worker,"fetch_comment_batch",return_value={"comments":records,"next_cursor":None}) as fetch:
        assert ingestion_worker.process_one_page(engine,settings,allow_analysis=True)
        persisted_ms=(time.perf_counter()-started)*1000
        assert not ingestion_worker.process_one_page(engine,settings,allow_analysis=True)
        assert fetch.call_count==1
    stage_start=time.perf_counter()
    stage_count=0
    for pool in ("text","image","gif","video","fusion"):
        while process_synthetic_stage(engine,pool,lambda pool,snapshot:"succeeded",workspace_id=scope["w"]):
            stage_count+=1
    stage_ms=(time.perf_counter()-stage_start)*1000
    with Session(engine) as db:
        assert db.get(CommentIngestionJob,jid).status=="completed"
        assert db.execute(text("SELECT total FROM analysis_run_statistics WHERE job_id=:j AND outcome='analyzed'"),{"j":jid}).scalar_one()==100
        assert db.execute(text("SELECT history_closed FROM analysis_runs WHERE job_id=:j"),{"j":jid}).scalar_one()==1
    return {"records":100,"synthetic_stages":stage_count,"persist_ms":round(persisted_ms,3),"mock_stage_ms":round(stage_ms,3),"batch_wall_ms":round((time.perf_counter()-started)*1000,3)}

def run():
    guard()
    settings=get_settings().model_copy(update={"comment_ingestion_enabled":True,
        "facebook_token_encryption_key":Fernet.generate_key().decode(),"meta_gateway_enabled":False,
        "media_storage_enabled":False,"meta_webhook_enabled":False})
    engine=get_engine()
    with engine.connect() as conn:
        assert conn.execute(text("SELECT current_database()")).scalar_one()=="safesphere_bench"
        assert conn.execute(text("SELECT count(*) FROM social_comments")).scalar_one()==0
        version=conn.execute(text("SHOW server_version")).scalar_one()
        pg_config={r.name:{"setting":r.setting,"unit":r.unit} for r in conn.execute(text(
            "SELECT name,setting,unit FROM pg_settings WHERE name IN ('max_wal_size','checkpoint_timeout','checkpoint_completion_target','fsync','synchronous_commit','full_page_writes')"))}
        assert all(pg_config[name]["setting"]=="on" for name in ("fsync","synchronous_commit","full_page_writes")), "Durable writes required for benchmark"
    report={"kind":"synthetic_disposable","postgres":version,"python":platform.python_version(),
            "cpu_count":os.cpu_count(),"platform":platform.platform(),"seed_batch":SEED_BATCH,"postgres_config":pg_config,"scales":[]}
    if Path("/proc/meminfo").exists():
        report["memory"]=Path("/proc/meminfo").read_text().splitlines()[0]
    out=Path("scale-report.json")
    misses=[]
    with patch.object(ingestion,"get_settings",return_value=settings),TestClient(app,base_url=ORIGIN) as client:
        signup=client.post("/auth/register",headers={"Origin":ORIGIN},json={"email":"bench-"+uuid4().hex+"@example.org",
            "password":"synthetic-bench-password","display_name":"Synthetic benchmark"})
        assert signup.status_code==201
        w=UUID(signup.json()["workspace_id"]);c=uuid4();p=uuid4()
        scope={"w":w,"c":c,"p":p}
        with Session(engine) as db:
            db.add(SocialConnection(id=c,workspace_id=w,provider="facebook",provider_account_id="123456",
              display_name="Synthetic Page",status="connected",is_demo=False,encrypted_token=encrypt_page_token("synthetic-only",settings),
              granted_scopes=["pages_show_list","pages_read_engagement","pages_read_user_content"],capabilities={"selected":True}))
            db.add(SocialPost(id=p,workspace_id=w,connection_id=c,provider_post_id="123456_789012",caption="Synthetic post",is_demo=False))
            db.commit()
        previous=0
        for target in TARGETS:
            seed_s=seed(engine,scope,previous,target);previous=target
            with engine.connect() as conn:
                sizes=conn.execute(text("""SELECT count(*) AS comments,
                  (SELECT count(*) FROM comment_versions WHERE post_id=:p) AS versions,
                  (SELECT count(*) FROM outbox_events WHERE post_id=:p) AS events,
                  (SELECT sum(total) FROM post_statistics WHERE post_id=:p) AS statistics
                  FROM social_comments WHERE post_id=:p"""),scope).mappings().one()
                assert sizes["comments"]==sizes["statistics"]==target
                assert sizes["versions"]>=target and sizes["events"]>=target
                db_bytes=conn.execute(text("SELECT pg_database_size(current_database())")).scalar_one()
                anchor=conn.execute(text("SELECT id,published_at FROM social_comments WHERE connection_id=:c AND provider_comment_id=:pid"),
                  {"c":c,"pid":"bench-"+str(target//2+1)}).one()
            base=f"/ingestion/posts/{p}/comments?limit=50"
            status=f"/ingestion/posts/status?post_ids={p}"
            cursor=ingestion._encode_cursor(SimpleNamespace(id=anchor.id,published_at=anchor.published_at),p,"all")
            def page_check(data):
                assert len(data["comments"])==50 and data["has_more"] and data["next_cursor"]
            def status_check(data):
                progress=data["posts"][0]["progress"]
                assert progress["saved_unique"]==target and progress["analysis"] is None
            first=timed_requests(client,"GET",base,concurrency=1,samples=1,check=page_check)
            cold_concurrent=timed_requests(client,"GET",base,check=page_check,samples=10)
            reads=timed_requests(client,"GET",base,check=page_check)
            filtered=timed_requests(client,"GET",base+"&content_type=gif",check=page_check)
            deep=timed_requests(client,"GET",base+"&cursor="+cursor,check=page_check)
            stats=timed_requests(client,"GET",status,check=status_check)
            enqueue=timed_requests(client,"POST","/ingestion/jobs",body={"post_ids":[str(p)]})
            with patch.object(ingestion_worker,"fetch_comment_batch",return_value={"comments":[],"next_cursor":None}):
                assert ingestion_worker.process_one_page(engine,settings)
            batch=mock_batch(engine,scope,settings,target)
            row={"comments":target,"seed_seconds":seed_s,"db_bytes":db_bytes,"seeded_rows":dict(sizes),
                 "first_single":first,"cold_concurrent":cold_concurrent,"first_page":reads,"filtered_page":filtered,"deep_page":deep,
                 "summary":stats,"enqueue":enqueue,"mock_batch":batch,
                 "plans":{"all":plan(engine,scope),"gif":plan(engine,scope,filtered=True),
                          "deep":plan(engine,scope,position=(anchor.published_at,anchor.id))}}
            report["scales"].append(row)
            out.write_text(json.dumps(report,indent=2,default=str),encoding="utf-8")
            print("SCALE_RESULT "+json.dumps(row,default=str),flush=True)
            for name,measurement,target_ms in (("first",reads,500),("filtered",filtered,500),("deep",deep,500),("summary",stats,1000),("enqueue",enqueue,500)):
                if measurement["p95_ms"]>=target_ms:
                    misses.append({"comments":target,"metric":name,"p95_ms":measurement["p95_ms"],"target_ms":target_ms})
            for name,query_plan in row["plans"].items():
                if not query_plan["uses_expected_index"] or query_plan["has_comment_seq_scan"]:
                    misses.append({"comments":target,"metric":name+"_query_plan",
                                   "expected_index":query_plan["expected_index"],"nodes":query_plan["nodes"]})
            report["threshold_misses"]=misses
            out.write_text(json.dumps(report,indent=2,default=str),encoding="utf-8")
    print("SCALE_COMPLETE "+json.dumps({"scales":[x["comments"] for x in report["scales"]],"postgres":version,"cpu_count":report["cpu_count"],"memory":report.get("memory"),"threshold_misses":misses}),flush=True)
    assert not misses, f"Scale acceptance target misses: {misses}"

if __name__=="__main__":
    run()
