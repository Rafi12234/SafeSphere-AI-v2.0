from types import SimpleNamespace
import threading
import pytest
from app import hackathon_scheduler
from app.hackathon_scheduler import cycle
from app.real_run import POOLS,STAGES

def test_sequential_pools_and_shared_hold():
    s=SimpleNamespace(gemini_paid_min_interval_seconds=6)
    order=[];busy=False
    def page(engine,after,limit):
        assert limit==1
        return [("w","j")] if after is None else []
    def worker(engine,settings,w,j,pool):
        nonlocal busy
        assert not busy
        busy=True;order.append(pool);busy=False
        return "completed"
    cursor={}
    assert cycle(None,s,cursor,page=page,worker=worker,ready=lambda e,n:n==6)=={"completed":len(POOLS)}
    assert order==list(POOLS)
    assert cycle(None,s,cursor,page=page,worker=worker,ready=lambda e,n:True)=={}
    order.clear()
    counts=cycle(None,s,cursor,page=page,worker=worker,ready=lambda e,n:False)
    assert counts["provider_hold"]==len(STAGES)
    assert order==[p for p in POOLS if p not in STAGES]


def test_round_robin_after_a_provider_dispatch():
    s=SimpleNamespace(gemini_paid_min_interval_seconds=6)
    cursors={}
    order=[]
    def page(engine,after,limit):
        return [("w","job2" if after else "job1")]
    def worker(engine,settings,w,j,pool):
        if pool in STAGES:order.append(pool)
        return "completed"
    def ready(engine,seconds):return not order
    for expected in STAGES:
        order.clear()
        cycle(None,s,cursors,page=page,worker=worker,ready=ready)
        assert order==[expected]


def test_hackathon_runtime_runs_pipeline_in_one_sequential_order(monkeypatch):
    from app import (a4_reports, ai_incidents, hackathon_report_worker,
                     hackathon_scheduler, ingestion_worker, media_worker,
                     processing_queue, webhook_worker)

    settings = SimpleNamespace(
        safesphere_profile="hackathon",
        comment_ingestion_enabled=True,
        meta_webhook_enabled=True,
        outbox_dispatch_enabled=True,
        media_storage_enabled=True,
        gemini_free_text_only=False,
        ai_real_scheduler_enabled=True,
        ai_incidents_enabled=True,
        ai_reports_enabled=True,
    )
    order = []
    monkeypatch.setattr(webhook_worker, "process_one_event",
                        lambda *a: order.append("webhook") or True)
    monkeypatch.setattr(ingestion_worker, "process_one_page",
                        lambda *a: order.append("ingestion") or True)
    monkeypatch.setattr(processing_queue, "dispatch_outbox",
                        lambda *a, **k: order.append("outbox") or 2)
    monkeypatch.setattr(media_worker, "process_one_media",
                        lambda *a: order.append("media") or True)
    monkeypatch.setattr(hackathon_scheduler, "configured", lambda s: True)
    monkeypatch.setattr(hackathon_scheduler, "cycle",
                        lambda *a: order.append("analysis") or {"completed": 1})
    monkeypatch.setattr(ai_incidents, "process_one",
                        lambda *a: order.append("incidents") or True)
    monkeypatch.setattr(hackathon_report_worker, "process_one",
                        lambda *a: order.append("draft") or "queued")
    monkeypatch.setattr(a4_reports, "process_one",
                        lambda *a: order.append("pdf") or "ready")

    counts = hackathon_scheduler.runtime_cycle(None, settings, {})

    assert order == ["webhook", "ingestion", "outbox", "media",
                     "analysis", "incidents", "draft", "pdf"]
    assert counts == {
        "webhook": 1, "ingestion": 1, "outbox": 2, "media": 1,
        "analysis_completed": 1, "incidents": 1,
        "draft_queued": 1, "pdf_ready": 1,
    }


def test_hackathon_text_only_runtime_skips_media_and_unconfigured_ai(monkeypatch):
    from app import hackathon_scheduler

    settings = SimpleNamespace(
        safesphere_profile="hackathon",
        comment_ingestion_enabled=False,
        outbox_dispatch_enabled=False,
        media_storage_enabled=True,
        gemini_free_text_only=True,
        ai_real_scheduler_enabled=True,
        ai_incidents_enabled=False,
        ai_reports_enabled=False,
    )
    monkeypatch.setattr(hackathon_scheduler, "configured", lambda s: False)

    assert hackathon_scheduler.runtime_cycle(None, settings, {}) == {}



def test_free_scheduler_dispatches_all_eighteen_available_projects(monkeypatch):
    from app import gemini_project_scheduler
    settings=SimpleNamespace(safesphere_profile="hackathon",ai_real_provider="gemini_free",
        gemini_free_text_only=False)
    monkeypatch.setattr(gemini_project_scheduler,"project_pool_status",
        lambda *a:{"available":18,"configured":18,"busy":0,"cooling_down":0,"disabled":0,"next_available_seconds":None})
    order=[]
    lock=threading.Lock()
    barrier=threading.Barrier(18)
    active=0
    maximum=0
    def page(engine,after,limit):
        return [("workspace","job")] if after is None else []
    def backlog(engine,stages):
        assert stages==tuple(STAGES)
        return [{"pool":"text","workspace_id":"workspace","job_id":"job","pending":18}]
    def worker(engine,settings,workspace,job,pool):
        nonlocal active,maximum
        if pool in STAGES:
            with lock:
                active+=1
                maximum=max(maximum,active)
            barrier.wait(timeout=5)
            with lock:
                active-=1
        order.append(pool)
        return "completed"
    counts=cycle(None,settings,{},page=page,worker=worker,backlog=backlog,
        ready=lambda *a:pytest.fail("Free Gemini must use per-project availability, not the paid-provider gate"))
    assert order[:2]==["history","fresh"]
    assert order[-1]=="fusion"
    assert order.count("text")==18
    assert maximum==18 and active==0
    assert counts=={"completed":21}


def test_free_scheduler_dispatches_nothing_when_all_projects_are_busy(monkeypatch):
    from app import gemini_project_scheduler
    settings=SimpleNamespace(safesphere_profile="hackathon",ai_real_provider="gemini_free",
        gemini_free_text_only=False)
    monkeypatch.setattr(gemini_project_scheduler,"project_pool_status",
        lambda *a:{"available":0,"configured":18,"busy":18,"cooling_down":0,"disabled":0,"next_available_seconds":None})
    order=[]
    def page(engine,after,limit):
        return [("workspace","job")] if after is None else []
    def backlog(engine,stages):
        return [{"pool":"text","workspace_id":"workspace","job_id":"job","pending":18}]
    def worker(engine,settings,workspace,job,pool):
        order.append(pool)
        return "completed"
    counts=cycle(None,settings,{},page=page,worker=worker,backlog=backlog,
        ready=lambda *a:pytest.fail("Free Gemini must not use the paid-provider gate"))
    assert order==["history","fresh","fusion"]
    assert not any(pool in STAGES for pool in order)
    assert counts=={"completed":3}



def test_free_scheduler_refills_a_freed_key_before_other_requests_finish(monkeypatch):
    from app import gemini_project_scheduler
    settings=SimpleNamespace(safesphere_profile="hackathon",ai_real_provider="gemini_free",
        gemini_free_text_only=False)
    status_calls=0
    def status(*a):
        nonlocal status_calls
        status_calls+=1
        if status_calls==1:
            return {"available":18,"configured":18,"busy":0,"cooling_down":0,"disabled":0,"next_available_seconds":None}
        return {"available":1,"configured":18,"busy":17,"cooling_down":0,"disabled":0,"next_available_seconds":None}
    monkeypatch.setattr(gemini_project_scheduler,"project_pool_status",status)
    lock=threading.Lock()
    barrier=threading.Barrier(18)
    release=threading.Event()
    refill_started=threading.Event()
    started=0
    active=0
    maximum=0
    order=[]
    def page(engine,after,limit):
        return [("workspace","job")] if after is None else []
    def backlog(engine,stages):
        return [{"pool":"text","workspace_id":"workspace","job_id":"job","pending":19}]
    def worker(engine,settings,workspace,job,pool):
        nonlocal started,active,maximum
        if pool in STAGES:
            with lock:
                index=started
                started+=1
                active+=1
                maximum=max(maximum,active)
            if index<18:
                barrier.wait(timeout=5)
                if index==0:
                    with lock:
                        active-=1
                    return "completed"
                release.wait(timeout=5)
            else:
                refill_started.set()
                release.set()
            with lock:
                active-=1
        order.append(pool)
        return "completed"
    result=[]
    thread=threading.Thread(target=lambda:result.append(cycle(None,settings,{},page=page,
        worker=worker,backlog=backlog,ready=lambda *a:pytest.fail("Paid provider gate used for free Gemini"))))
    thread.start()
    assert refill_started.wait(timeout=8), "19th task was not dispatched when one key became free"
    release.set()
    thread.join(timeout=10)
    assert not thread.is_alive()
    assert started==19 and maximum==18 and active==0
    assert result==[{"completed":22}]
