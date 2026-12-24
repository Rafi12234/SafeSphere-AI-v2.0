"""Optional metadata-only outbox dispatcher. Never executes AI."""
import argparse
import logging
import signal
import time
from .config import get_settings
from .db import get_engine
from .processing_queue import dispatch_outbox
from .ingestion_worker import check_worker_ready

def run(*,check_only=False):
    settings=get_settings()
    engine=get_engine()
    check_worker_ready(engine,settings)
    if check_only:
        return
    if not settings.outbox_dispatch_enabled:
        raise SystemExit("OUTBOX_DISPATCH_ENABLED must be true")
    stopped=False
    def stop(*args):
        nonlocal stopped
        stopped=True
    signal.signal(signal.SIGINT,stop)
    signal.signal(signal.SIGTERM,stop)
    log=logging.getLogger("safesphere.outbox")
    while not stopped:
        try:
            count=dispatch_outbox(engine)
        except Exception:
            log.error("Outbox dispatch iteration failed")
            count=0
        if not count:
            time.sleep(1)

if __name__=="__main__":
    parser=argparse.ArgumentParser(description="SafeSphere durable metadata outbox dispatcher")
    parser.add_argument("--check",action="store_true")
    run(check_only=parser.parse_args().check)
