"""One in-process runtime for the local hackathon profile.

The API process owns one scheduler thread. The functions below reuse the
existing ingestion, storage, analysis, incident and report services; they are
not separate processes or terminals. Advanced deployments keep their own
worker entry points.
"""
import logging
import sqlite3
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.orm import Session

from .real_run import STAGES, configured, process_one, enabled_stages
from .real_scheduler import run_page

LOG = logging.getLogger("safesphere.hackathon")


# Paid providers use a single global dispatch gate. Free Gemini uses the
# separate per-project scheduler below.
def provider_ready(engine, seconds):
    with Session(engine) as db:
        return db.execute(text("""SELECT NOT EXISTS(
            SELECT 1 FROM ai_cost_reservations r JOIN ai_price_catalog p ON p.id=r.price_id
            JOIN model_registry m ON m.id=p.model_revision_id WHERE m.provider IN ('gemini_paid','gemini_free')
            AND (r.status IN ('submitted','ambiguous') OR r.submitted_at>now()-make_interval(secs=>:seconds))
            )"""), {"seconds": seconds}).scalar_one()


def cooldown(db):
    return db.execute(text("""SELECT max(available_at) FROM processing_tasks
        WHERE last_error='Gemini quota reached' AND available_at>now()
          AND status IN ('retry','dead')""")).scalar_one()


def free_quota_remaining(engine, settings):
    if getattr(settings, "ai_real_provider", None) != "gemini_free":
        return 2**31-1
    with Session(engine) as db:
        used=db.execute(text("""SELECT count(*) FROM ai_cost_reservations r JOIN ai_price_catalog p ON p.id=r.price_id
            JOIN model_registry m ON m.id=p.model_revision_id WHERE m.provider='gemini_free' AND r.submitted_at >=
            date_trunc('day',now() AT TIME ZONE 'America/Los_Angeles') AT TIME ZONE 'America/Los_Angeles'""")).scalar_one()
    return max(0,settings.gemini_free_max_requests_per_day-int(used))


def free_quota_ready(engine, settings):
    return free_quota_remaining(engine, settings) > 0


def _run_pool(engine,settings,cursors,pool,page,worker,counts):
    rows=page(engine,cursors.get(pool),limit=1)
    if not rows:
        cursors[pool]=None
        return
    workspace,job=rows[0]
    cursors[pool]=job
    try:
        result=worker(engine,settings,workspace,job,pool)
    except Exception:
        LOG.exception("Analysis pool %s failed; it will be retried",pool)
        result="error"
    counts[result]=counts.get(result,0)+1
    return result


def cycle(engine, settings, cursors, *, page=run_page, worker=process_one, ready=provider_ready):
    """Advance durable queues; free Gemini stages fan out only across free project slots."""
    counts={}
    offset=cursors.get("_stage_offset",0)
    allowed=enabled_stages(settings)
    stages=allowed[offset:]+allowed[:offset]

    # History and fresh-event routing must finish before their AI stage tasks are selected.
    if getattr(settings,"ai_real_provider",None)=="gemini_free" and len(allowed)>1:
        for pool in ("history","fresh"):
            _run_pool(engine,settings,cursors,pool,page,worker,counts)
        from .gemini_project_scheduler import project_pool_status
        try:
            pool_state=project_pool_status(engine,settings)
        except ValueError:
            LOG.error("Gemini project keyring configuration is invalid; analysis remains queued")
            pool_state={"available":0}
        remaining=free_quota_remaining(engine,settings)
        dispatch_limit=min(
            max(1,settings.gemini_free_max_concurrent_projects),
            pool_state["available"],remaining,len(stages))
        stage_jobs=[]
        for pool in stages:
            if len(stage_jobs)>=dispatch_limit:
                break
            rows=page(engine,cursors.get(pool),limit=1)
            if not rows:
                cursors[pool]=None
                continue
            workspace,job=rows[0]
            cursors[pool]=job
            stage_jobs.append((pool,workspace,job))
        if stage_jobs:
            # Advance fairly even when an earlier stage is idle or blocked.
            cursors["_stage_offset"]=(allowed.index(stage_jobs[-1][0])+1)%len(allowed)
            # PostgreSQL project-row locks ensure concurrent calls receive different
            # projects. A project has at most one in-flight provider request.
            with ThreadPoolExecutor(max_workers=len(stage_jobs),thread_name_prefix="safesphere-gemini") as executor:
                futures={executor.submit(worker,engine,settings,w,j,pool):pool
                         for pool,w,j in stage_jobs}
                pending=set(futures)
                while pending:
                    done,pending=wait(pending,timeout=15,return_when=FIRST_COMPLETED)
                    if not done:
                        try:
                            from .ops import heartbeat
                            heartbeat(engine,settings,"hackathon_scheduler")
                        except Exception:
                            LOG.warning("Scheduler heartbeat refresh failed during Gemini analysis")
                        continue
                    for future in done:
                        pool=futures[future]
                        try:
                            result=future.result()
                        except Exception:
                            LOG.exception("Gemini analysis stage %s failed; it will be retried",pool)
                            result="error"
                        counts[result]=counts.get(result,0)+1
                    try:
                        from .ops import heartbeat
                        heartbeat(engine,settings,"hackathon_scheduler")
                    except Exception:
                        LOG.warning("Scheduler heartbeat refresh failed during Gemini analysis")
        _run_pool(engine,settings,cursors,"fusion",page,worker,counts)
        return counts

    pools=("history","text") if allowed==("text",) else ("history","fresh",*stages,"fusion")
    for pool in pools:
        project_available=True
        if pool in STAGES and getattr(settings,"ai_real_provider",None)=="gemini_free":
            from .gemini_project_scheduler import project_pool_status
            try:
                project_available=project_pool_status(engine,settings)["available"]>0
            except ValueError:
                LOG.error("Gemini project keyring configuration is invalid; analysis remains queued")
                project_available=False
        elif pool in STAGES:
            project_available=ready(engine,settings.gemini_paid_min_interval_seconds)
        if pool in STAGES and (not project_available or not free_quota_ready(engine,settings)):
            counts["provider_hold"]=counts.get("provider_hold",0)+1
            continue
        result=_run_pool(engine,settings,cursors,pool,page,worker,counts)
        if pool in STAGES and result not in (None,"idle","blocked","disabled"):
            cursors["_stage_offset"]=(allowed.index(pool)+1)%len(allowed)
    return counts


def runtime_cycle(engine, settings, cursors):
    """Run every hackathon queue sequentially inside the API process."""
    counts = {}

    # 1. Fetch and persist one Facebook comment page; handle webhook updates.
    if settings.comment_ingestion_enabled:
        if settings.meta_webhook_enabled:
            try:
                from .webhook_worker import process_one_event
                if process_one_event(engine, settings):
                    counts["webhook"] = 1
            except Exception:
                LOG.error("Facebook webhook step failed; it will be retried")
        try:
            from .ingestion_worker import process_one_page
            if process_one_page(engine, settings):
                counts["ingestion"] = 1
        except Exception:
            LOG.error("Facebook comment ingestion step failed; it will be retried")

    # 2. Route persisted events to the durable analysis queue.
    if settings.outbox_dispatch_enabled:
        try:
            from .processing_queue import dispatch_outbox
            dispatched = dispatch_outbox(engine, limit=100)
            if dispatched:
                counts["outbox"] = dispatched
        except Exception:
            LOG.error("Outbox step failed; it will be retried")

    # 3. Capture one supported image/GIF/video asset into private Cloudinary.
    if settings.media_storage_enabled and not settings.gemini_free_text_only:
        try:
            from .media_worker import process_one_media
            if process_one_media(engine, settings):
                counts["media"] = 1
        except Exception:
            LOG.error("Media capture step failed; it will be retried")

    # 4. Analyze text and media. Free Gemini stages fan out only across ready,
    # independently quota-scoped projects; each project has one in-flight call.
    if settings.ai_real_scheduler_enabled and configured(settings):
        analysis = cycle(engine, settings, cursors)
        for name, value in analysis.items():
            counts["analysis_" + name] = value

    # 5. Project findings into incidents, then prepare and render PDF drafts.
    if settings.ai_incidents_enabled:
        try:
            from .ai_incidents import process_one
            if process_one(engine):
                counts["incidents"] = 1
        except Exception:
            LOG.error("Incident processing step failed; it will be retried")

    if settings.safesphere_profile == "hackathon" and settings.ai_reports_enabled:
        try:
            from .hackathon_report_worker import process_one
            result = process_one(engine, settings)
            if result not in ("idle", "disabled"):
                counts["draft_" + str(result)] = 1
        except Exception:
            LOG.error("Report draft step failed; it will be retried")

    if settings.ai_reports_enabled:
        try:
            from .a4_reports import process_one
            result = process_one(engine, settings)
            if result not in ("idle", "disabled"):
                counts["pdf_" + str(result)] = 1
        except Exception:
            LOG.error("PDF rendering step failed; it will be retried")

    return counts


def _did_work(counts):
    direct = ("webhook", "ingestion", "outbox", "media", "incidents")
    if any(counts.get(name, 0) for name in direct):
        return True
    if any(counts.get("analysis_" + name, 0) for name in
           ("fetched", "routed", "hydrated", "completed", "reused")):
        return True
    if any(counts.get("draft_" + name, 0) for name in ("queued", "skipped", "done")):
        return True
    return any(counts.get("pdf_" + name, 0) for name in ("ready", "failed", "ambiguous"))


def _embedded_loop(settings, stop_event):
    from .config import get_settings
    from .db import get_engine

    engine = get_engine()
    root = Path(__file__).resolve().parents[1] / "eval_runs"
    root.mkdir(parents=True, exist_ok=True)
    lock = sqlite3.connect(root / "hackathon_scheduler.lock.sqlite", timeout=0, isolation_level=None)
    try:
        try:
            lock.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError:
            LOG.warning("A SafeSphere hackathon scheduler is already running; this API instance will not start a second one")
            return

        cursors = {}
        next_schedule_scan = 0.0
        next_ops_sample = 0.0
        LOG.info("Single in-process SafeSphere hackathon scheduler started")
        while not stop_event.is_set():
            now = time.monotonic()
            if settings.comment_scheduler_enabled and now >= next_schedule_scan:
                try:
                    from .reconciliation import enqueue_due
                    enqueue_due(engine, settings)
                except Exception:
                    LOG.error("Scheduled Facebook refresh check failed; it will be retried")
                next_schedule_scan = now + 10

            try:
                counts = runtime_cycle(engine, settings, cursors)
                from .ops import heartbeat
                heartbeat(engine, settings, "hackathon_scheduler")
                if settings.ops_enabled and now >= next_ops_sample:
                    try:
                        from .ops import collect
                        collect(engine, settings)
                    except Exception:
                        LOG.warning("Operational sample unavailable")
                    next_ops_sample = now + 60
                stop_event.wait(0.1 if _did_work(counts) else 1.0)
            except Exception:
                LOG.exception("SafeSphere background scheduler iteration failed; it will retry")
                try:
                    from .ops import heartbeat
                    heartbeat(engine, settings, "hackathon_scheduler", error=True)
                except Exception:
                    pass
                stop_event.wait(2.0)
        LOG.info("Single in-process SafeSphere hackathon scheduler stopped")
    finally:
        lock.close()


class RuntimeHandle:
    def __init__(self, settings):
        self.stop_event = threading.Event()
        self.thread = threading.Thread(
            target=_embedded_loop,
            args=(settings, self.stop_event),
            name="safesphere-hackathon-scheduler",
            daemon=True,
        )
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        self.thread.join(timeout=15)


def start_embedded(settings):
    """Start one background scheduler thread when the Hackathon API starts."""
    if settings.safesphere_profile != "hackathon":
        return None
    return RuntimeHandle(settings)


def main():
    from .config import get_settings

    settings = get_settings()
    if settings.safesphere_profile != "hackathon":
        raise SystemExit("The embedded scheduler is only for the hackathon profile")
    handle = start_embedded(settings)
    if handle is None:
        return
    try:
        handle.thread.join()
    except KeyboardInterrupt:
        handle.stop()


if __name__ == "__main__":
    main()
