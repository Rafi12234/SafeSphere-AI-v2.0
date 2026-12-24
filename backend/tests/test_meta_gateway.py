"""Provider gateway tests; synthetic traffic only, never real Graph load."""
from datetime import datetime, timezone, timedelta
import os
from uuid import uuid4
from types import SimpleNamespace
import httpx
import pytest
from sqlalchemy import text
from app import meta_gateway as gateway, facebook_service
from app.config import get_settings
from app.db import get_engine


def test_usage_headers_and_regain_time_are_sanitized():
    usage = gateway.parse_usage(httpx.Headers({
        "X-App-Usage": '{"call_count":60,"total_cputime":80,"total_time":10}',
        "X-Business-Use-Case-Usage": '{"private-business":[{"call_count":96,"estimated_time_to_regain_access":19}]}',
        "Retry-After": "40",
    }))
    assert (usage.app,usage.business,usage.regain_seconds,usage.retry_after_seconds)==(80,96,1140,40)
    assert "private-business" not in repr(usage)
    assert gateway.parse_usage(httpx.Headers({"X-App-Usage":"invalid"})).app is None


def test_budget_key_stable_for_same_page_after_token_rotation():
    settings = SimpleNamespace(facebook_app_id="ci-app",facebook_app_secret="ci-secret",
        meta_app_min_interval_ms=250,meta_page_min_interval_ms=1000)
    first = gateway.buckets(settings,"old-secret-token","123")
    second = gateway.buckets(settings,"new-secret-token","123")
    assert first==second
    assert len(first)==2 and all(len(b.key)==64 for b in first)
    assert first != gateway.buckets(settings,"old-secret-token","456")
    assert "secret" not in repr(first)


def test_gateway_denial_never_calls_provider(monkeypatch):
    settings=get_settings().model_copy(update={"meta_gateway_enabled":True,
        "facebook_app_id":"ci","facebook_app_secret":"ci"})
    monkeypatch.setattr(gateway,"acquire",lambda limits:30)
    with httpx.Client(transport=httpx.MockTransport(lambda req: pytest.fail("Provider must not be called"))) as client:
        with pytest.raises(facebook_service.MetaAPIError) as exc:
            facebook_service.graph_get(client,settings,"123/comments","secret",page_id="123")
    assert exc.value.status==429 and exc.value.local_budget and exc.value.retry_after_seconds==30


def test_provider_429_observes_headers_even_non_json(monkeypatch):
    settings=get_settings().model_copy(update={"meta_gateway_enabled":True,
        "facebook_app_id":"ci","facebook_app_secret":"ci"})
    monkeypatch.setattr(gateway,"acquire",lambda limits:0)
    seen=[]
    def observe(limits,headers,status,code):
        seen.append((status,headers["retry-after"]))
        return 180
    monkeypatch.setattr(gateway,"observe",observe)
    with httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(429,text="not json",headers={"Retry-After":"180"}))) as client:
        with pytest.raises(facebook_service.MetaAPIError) as exc:
            facebook_service.graph_get(client,settings,"123/comments","secret",page_id="123")
    assert seen==[(429,"180")]
    assert exc.value.status==429 and not exc.value.local_budget and exc.value.retry_after_seconds==180


@pytest.mark.skipif(os.getenv("SAFESPHERE_RUN_DB_TESTS")!="1",reason="Disposable PG only")
def test_shared_budget_across_connections_and_cooldown_is_monotonic():
    settings=get_settings().model_copy(update={"facebook_app_id":uuid4().hex,
        "meta_app_min_interval_ms":1000,"meta_page_min_interval_ms":1000})
    first=gateway.buckets(settings,"one","123")
    second=gateway.buckets(settings,"two","456")
    engine=get_engine()
    assert gateway.reserve(engine,first)==0
    assert gateway.reserve(engine,second)>0  # Shared app cap across Pages.
    assert gateway.record(engine,first,gateway.Usage(app=98,regain_seconds=180),True)==180
    gateway.record(engine,first,gateway.Usage(app=1),False)
    assert gateway.reserve(engine,second)>100  # Low usage cannot shorten active cooldown.
    with engine.connect() as conn:
        row=conn.execute(text("SELECT throttled_count,granted_count FROM meta_rate_buckets WHERE bucket_key=:key"),
                         {"key":next(b.key for b in first if b.scope=="app")}).one()
        assert row.throttled_count==1 and row.granted_count==1


@pytest.mark.skipif(os.getenv("SAFESPHERE_RUN_DB_TESTS")!="1",reason="Disposable PG only")
def test_ss011_concurrent_shared_gateway_has_one_winner():
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    settings=get_settings().model_copy(update={"facebook_app_id":uuid4().hex,
        "meta_app_min_interval_ms":60000,"meta_page_min_interval_ms":60000})
    engine=get_engine()
    barrier=Barrier(4)
    def reserve(i):
        barrier.wait(timeout=10)
        return gateway.reserve(engine,gateway.buckets(settings,"ci-only",str(i)))
    with ThreadPoolExecutor(max_workers=4) as pool:
        values=list(pool.map(reserve,range(4)))
    assert sum(x==0 for x in values)==1
    assert all(x>=0 for x in values)
