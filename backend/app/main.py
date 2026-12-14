"""FastAPI application entry point for the Knowledge Intelligence Platform."""

from contextlib import asynccontextmanager
from pathlib import Path
from threading import BoundedSemaphore
from time import time

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from app.api.v1.router import api_v1_router
from app.core.config import get_capacity_profile, settings
from app.core.demo import DemoSession, active_demo, demo_ip, reserve_demo
from app.core.exceptions import (
    AppException,
    app_exception_handler,
    error_payload,
    register_exception_handlers,
)
from app.core.logging import setup_logging
from app.core.workspace_registry import BROWSER_COOKIE, get_workspace_registry
from app.middleware.request_logging import RequestLoggingMiddleware
from app.services.documents.jobs import get_ingestion_jobs


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Initialize application services on startup and clean up on shutdown."""
    setup_logging()
    get_workspace_registry()
    jobs = get_ingestion_jobs()
    jobs.start()
    try:
        yield
    finally:
        from app.core.async_executor import shutdown_executor

        jobs.stop()
        shutdown_executor(wait=False)


app = FastAPI(
    title=settings.app_name,
    description=(
        "Workspace-scoped document retrieval and Retrieval-Augmented Generation (RAG) "
        "platform with multi-tenant isolation, semantic vector search, "
        "source-grounded question answering, and structured citation provenance."
    ),
    version=settings.app_version,
    lifespan=lifespan,
)

app.add_middleware(RequestLoggingMiddleware)
register_exception_handlers(app)
app.include_router(api_v1_router, prefix="/api/v1")
_upload_slots = BoundedSemaphore(4)


def _admit_demo_request(request: Request, workspace: str) -> DemoSession | None:
    registry = get_workspace_registry()
    expires = registry.demo_expiry(workspace)
    if (
        expires is None
        or expires <= time()
        or not any(
            info["workspace_id"] == workspace
            for info in registry.browser_workspaces(request.cookies.get(BROWSER_COOKIE))
        )
    ):
        return None
    reserve_demo(
        registry,
        [
            (f"session:{workspace}", 60, settings.demo_requests_per_session_minute, 1),
            (
                f"ip:{demo_ip(request, settings)}",
                60,
                settings.demo_requests_per_ip_minute,
                1,
            ),
        ],
    )
    path = request.url.path.rstrip("/")
    if request.method == "POST" and (
        path == "/api/v1/documents"
        or path.endswith(("/replace", "/reindex", "/rebuild-derived"))
    ):
        raise AppException(
            "Use Document Library batch uploads in the demo.",
            code="demo_batch_only",
            status_code=403,
        )
    max_body = (
        settings.demo_max_upload_bytes * 3 + 65536
        if path == "/api/v1/ingestion/batches"
        else 32768
    )
    try:
        size = int(request.headers.get("content-length", "0"))
    except ValueError:
        size = -1
    if request.headers.get("transfer-encoding") or not 0 <= size <= max_body:
        raise AppException(
            "This request exceeds the demo size limit.",
            code="demo_body_limit",
            status_code=413,
        )
    return DemoSession(workspace, expires, registry, settings)


@app.middleware("http")
async def limit_demo_requests(request: Request, call_next):
    workspace = request.headers.get("x-kip-workspace-id", "").strip()
    if not settings.public_demo_enabled or not workspace.startswith("demo_"):
        return await call_next(request)
    try:
        demo = await run_in_threadpool(_admit_demo_request, request, workspace)
    except AppException as exc:
        return await app_exception_handler(request, exc)
    token = active_demo.set(demo)
    try:
        response = await call_next(request)
        if demo is not None:
            response.headers["Cache-Control"] = "no-store"
        return response
    finally:
        active_demo.reset(token)


@app.middleware("http")
async def bound_uploads(request: Request, call_next):
    path = request.url.path.rstrip("/")
    is_batch = path == "/api/v1/ingestion/batches"
    is_upload = request.method == "POST" and (
        is_batch
        or path == "/api/v1/documents"
        or (path.startswith("/api/v1/documents/") and path.endswith("/replace"))
    )
    if not is_upload:
        return await call_next(request)
    try:
        length = int(request.headers.get("content-length", ""))
    except ValueError:
        return JSONResponse(
            status_code=411,
            content=error_payload(
                "upload_length_required",
                "Send the upload with a Content-Length header.",
            ),
        )
    capacity = get_capacity_profile()
    upload_limit = (
        capacity.max_temporary_bytes if is_batch else capacity.max_upload_bytes
    )
    if length < 0 or length > upload_limit + 64 * 1024:
        return JSONResponse(
            status_code=413,
            content=error_payload(
                "upload_too_large", "The file exceeds the workspace upload limit."
            ),
        )
    if not _upload_slots.acquire(blocking=False):
        return JSONResponse(
            status_code=429,
            content=error_payload(
                "uploads_busy", "Other uploads are processing. Retry shortly."
            ),
            headers={"Retry-After": "2"},
        )
    try:
        return await call_next(request)
    finally:
        _upload_slots.release()


@app.get("/health")
def health_check() -> dict[str, str]:
    """Return a simple health status for operational monitoring."""
    return {"status": "healthy"}


@app.get("/ready")
def readiness_check() -> dict[str, str]:
    """Return application-level readiness to serve requests."""
    report = {"status": "ready"}
    if settings.deployment_profile != "cloud" and settings.dev_startup_id:
        report["startup_id"] = settings.dev_startup_id
    return report


_frontend = Path(__file__).resolve().parents[2] / "frontend-web" / "dist"
if (_frontend / "index.html").is_file():
    app.mount("/", StaticFiles(directory=_frontend, html=True), name="react-frontend")
