from contextlib import asynccontextmanager
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from time import monotonic
from . import ops

from .auth import router as auth_router
from .authors import router as authors_router
from .lifecycle import router as lifecycle_router
from .facebook import _require_origin
from .facebook import router as facebook_router
from .posts import router as posts_router
from .comments import router as comments_router
from .ingestion import router as ingestion_router
from .scans import router as scans_router
from .webhooks import router as webhook_router
from .stored_media import router as media_router
from .config import get_settings
from .db import get_db


@asynccontextmanager
async def lifespan(app: FastAPI):
    """The hackathon API owns the one sequential background runtime."""
    runtime = None
    settings = get_settings()
    if settings.safesphere_profile == "hackathon":
        from .hackathon_scheduler import start_embedded
        runtime = start_embedded(settings)
        app.state.hackathon_runtime = runtime
    try:
        yield
    finally:
        if runtime is not None:
            runtime.stop()


app = FastAPI(title="SafeSphere AI Demo API", version="0.1.0", lifespan=lifespan)


@app.middleware("http")
async def origin_check(request: Request, call_next):
    # Browser write requests must originate from the configured frontend.
    if request.method in ("POST", "PUT", "PATCH", "DELETE") and not (request.method == "POST" and request.url.path in ("/webhooks/meta", "/webhooks/telegram")):
        try:
            _require_origin(request, get_settings())
        except HTTPException:
            return JSONResponse(status_code=403, content={"detail": "Invalid request origin"})
    started = monotonic()
    try:
        response = await call_next(request)
    except Exception:
        if get_settings().ops_enabled:
            ops.api_record((monotonic() - started) * 1000, 500)
        raise
    if get_settings().ops_enabled:
        ops.api_record((monotonic() - started) * 1000, response.status_code)
    # The session endpoint is authoritative, not cookie presence. Clear a
    # rejected cookie, including pre-SS-010 tokens and revoked sessions.
    if request.url.path == "/auth/me" and response.status_code == 401:
        settings = get_settings()
        response.delete_cookie(settings.cookie_name, path="/", samesite="lax",
                               secure=settings.cookie_secure, httponly=True)
    response.headers["Cache-Control"] = "no-store, private"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@app.get("/health")
def health():
    return {"status": "ok", "service": "safesphere-api"}


@app.get("/health/db")
def db_health(db: Session = Depends(get_db)):
    try:
        db.execute(text("SELECT 1"))
    except SQLAlchemyError as exc:
        raise HTTPException(status_code=503, detail="Database unavailable") from exc
    return {"status": "ok", "database": "connected"}


app.include_router(auth_router)
app.include_router(facebook_router)
app.include_router(posts_router)
app.include_router(comments_router)
app.include_router(ingestion_router)
app.include_router(scans_router)

app.include_router(lifecycle_router)

app.include_router(authors_router)

app.include_router(webhook_router)

app.include_router(media_router)

from .analysis_api import router as analysis_router
app.include_router(analysis_router)

from .incidents_api import router as incidents_router
app.include_router(incidents_router)

from .evidence_api import router as evidence_router
app.include_router(evidence_router)

from .policy_api import router as policy_router
app.include_router(policy_router)

from .reports_api import router as reports_router
app.include_router(reports_router)

from .mcp_tools import router as mcp_router
app.include_router(mcp_router)

from .a5_api import router as a5_router
app.include_router(a5_router)

from .telegram_api import router as telegram_router
app.include_router(telegram_router)

from .revisions_api import router as revision_router
app.include_router(revision_router)
from .mcp_actions import router as mcp_actions_router
app.include_router(mcp_actions_router)

from .delivery_api import router as delivery_router
app.include_router(delivery_router)

from .billing_api import router as billing_router
app.include_router(billing_router)


@app.get("/health/latency")
def latency(request: Request):
    from hmac import compare_digest
    s = get_settings()
    token = request.headers.get("X-SafeSphere-Ops-Token", "")
    if not s.ops_enabled or len(s.ops_metrics_token) < 32 or not compare_digest(token.encode(), s.ops_metrics_token.encode()):
        raise HTTPException(404, "Metrics unavailable")
    return ops.api_snapshot()


from .hackathon_api import router as hackathon_router
app.include_router(hackathon_router)
