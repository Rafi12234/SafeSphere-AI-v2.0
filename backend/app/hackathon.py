"""Start the local SafeSphere API; its lifespan starts one sequential scheduler."""
import argparse
import subprocess

from .config import get_settings
from .db import get_engine
from .database_preflight import inspect
from .facebook_service import require_facebook_setup
from .media_storage import report_storage_configured
from .ingestion_worker import check_worker_ready


def _check_pdf_runtime(settings):
    if not settings.ai_reports_enabled:
        return
    try:
        from .report_pdf import check_font
        check_font()
        # Catch a missing PDF runtime before the first report is requested.
        from weasyprint import HTML  # noqa: F401
    except (ValueError, OSError, ImportError, subprocess.SubprocessError):
        raise SystemExit("Install WeasyPrint, Pango, fontconfig and Noto Sans Bengali for PDF rendering") from None


def _check_real_workflow(settings):
    if not settings.ai_real_scheduler_enabled:
        return
    from .real_run import configured
    if not configured(settings):
        raise SystemExit("Gemini real-content workers are not ready: check provider, Cloudinary and media decoder configuration")
    required = ("ai_incidents_enabled", "ai_evidence_enabled", "ai_reports_enabled", "ai_revisions_enabled", "ai_delivery_enabled")
    if not all(getattr(settings, name, False) for name in required):
        raise SystemExit("Hackathon reports, human review, revisions and trial delivery must be enabled")


def _check_trial_email(settings):
    if not settings.ai_real_scheduler_enabled or settings.gemini_free_text_only:
        return
    from .trial_mail import recipient
    if not recipient(settings):
        raise SystemExit("Set SMTP_EMAIL, a Gmail SMTP_APP_PASSWORD and CYBERCRIME_EMAIL for the personal trial inbox")


def check():
    """Optional strict, read-only preflight. Normal API startup does not require it."""
    s = get_settings()
    if s.safesphere_profile != "hackathon":
        raise SystemExit("Set SAFESPHERE_PROFILE=hackathon in backend/.env")
    try:
        require_facebook_setup(s)
        from .gemini_demo_transport import keys,project_keyring
        from .gemini_paid_provider import enabled as paid_enabled
        from .gemini_free_provider import enabled as free_enabled
        if s.ai_real_provider == "gemini_free":
            try:
                project_keyring(s)
            except ValueError as exc:
                raise SystemExit(str(exc)) from None
        if not report_storage_configured(s):
            raise SystemExit("Configure private Cloudinary credentials (or the documented text-only local PDF store)")
        provider_ready = (
            paid_enabled(s) if s.ai_real_provider == "gemini_paid"
            else free_enabled(s) if s.ai_real_provider == "gemini_free"
            else bool(keys(s))
        )
        if not provider_ready:
            raise SystemExit("Gemini credentials/provider configuration is incomplete")
        if s.gemini_free_text_only:
            from .local_pdf import LocalPDF
            from .media_storage import StorageError
            try:
                LocalPDF(s)
            except StorageError:
                raise SystemExit("Check local report storage permissions") from None
        _check_real_workflow(s)
        _check_trial_email(s)
        _check_pdf_runtime(s)
        engine = get_engine()
        with engine.connect() as db:
            report = inspect(db)
        if not report["schema_and_checked_links_ready"]:
            raise SystemExit("Database preflight failed: back up and upgrade to current Alembic head")
        check_worker_ready(engine, s)
    except SystemExit:
        raise
    except Exception:
        raise SystemExit("Hackathon preflight failed: review credentials and database connectivity; no data changed") from None
    print("Read-only configuration, PDF and database preflight passed. Live Facebook, Cloudinary, Gemini and SMTP calls still require a controlled smoke test.", flush=True)
    return s


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Run optional read-only preflight without starting the API")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()

    if args.check:
        check()
        return

    # FastAPI lifespan starts the one embedded scheduler. No subprocesses,
    # worker terminals, Redis or separate scheduler command are required.
    import uvicorn
    uvicorn.run("app.main:app", host=args.host, port=args.port, access_log=False, reload=False)


if __name__ == "__main__":
    main()
