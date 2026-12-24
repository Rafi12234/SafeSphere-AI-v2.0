from types import SimpleNamespace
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
