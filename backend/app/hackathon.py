"""Single-command local API + capture workers. Never migrates or approves data."""
import argparse,subprocess,sys,time
from pathlib import Path
from .config import get_settings
from .db import get_engine
from .database_preflight import inspect
from .facebook_service import require_facebook_setup
from .media_storage import report_storage_configured
from .ingestion_worker import check_worker_ready

def check():
    s=get_settings()
    if s.safesphere_profile!="hackathon":raise SystemExit("Set SAFESPHERE_PROFILE=hackathon in backend/.env")
    try:
        require_facebook_setup(s)
        from .gemini_demo_transport import keys
        from .gemini_paid_provider import enabled as paid_enabled
        from .gemini_free_provider import enabled as free_enabled
        if not report_storage_configured(s) or not (paid_enabled(s) if s.ai_real_provider=="gemini_paid" else free_enabled(s) if s.ai_real_provider=="gemini_free" else keys(s)):
            raise ValueError("Credentials missing")
        if s.gemini_free_text_only:
            from .local_pdf import LocalPDF
            from .report_pdf import check_font
            from .media_storage import StorageError
            try:
                LocalPDF(s)
            except StorageError:
                raise SystemExit("Check Linux/WSL home directory permissions for ~/.safesphere-reports (0700)") from None
            try:
                check_font()
                from weasyprint import HTML
            except (ValueError, OSError, ImportError, subprocess.SubprocessError):
                raise SystemExit("Install WeasyPrint, Pango, fontconfig and Noto Sans Bengali for PDF rendering") from None
        engine=get_engine()
        with engine.connect() as db:report=inspect(db)
        if not report["schema_and_checked_links_ready"]:
            raise SystemExit("Database preflight failed: backup and upgrade to current Alembic head, then run python -m app.database_preflight")
        check_worker_ready(engine,s)
    except SystemExit:raise
    except Exception:raise SystemExit("Hackathon preflight failed: review credentials and database connectivity; no data changed") from None
    print("Local configuration and database checks passed; live provider credentials/retention remain to be verified.",flush=True)

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("--check",action="store_true");args=p.parse_args()
    check()
    if args.check:return
    root=Path(__file__).resolve().parents[1];children=[]
    commands=[["uvicorn","app.main:app","--host","127.0.0.1","--port","8000","--no-access-log"],
        ["app.ingestion_worker"],["app.outbox_dispatcher"]]
    s=get_settings()
    if not s.gemini_free_text_only:
        commands.append(["app.media_worker"])
    if s.ai_real_scheduler_enabled:
        from .real_run import configured
        if not configured(s):raise SystemExit("Gemini real-content configuration incomplete: verify transfer and decoder approvals")
        commands.extend([["app.hackathon_scheduler"],["app.ai_incidents"],["app.hackathon_report_worker"],["app.a4_reports"]])
    try:
        for cmd in commands:children.append(subprocess.Popen([sys.executable,"-m",*cmd],cwd=root))
        while all(c.poll() is None for c in children):time.sleep(0.5)
        raise SystemExit("A backend process exited; inspect the redacted worker message")
    except KeyboardInterrupt:pass
    finally:
        for c in children:
            if c.poll() is None:c.terminate()
        for c in children:
            try:c.wait(timeout=5)
            except subprocess.TimeoutExpired:c.kill();c.wait()
if __name__=="__main__":main()
