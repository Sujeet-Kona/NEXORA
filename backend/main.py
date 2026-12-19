import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text

from backend.api.v1.router import router as api_router
from backend.core.config import settings
from backend.core.exception_handlers import register_exception_handlers
from backend.core.logging import LOGGER_NAME, configure_logging
from backend.core.middleware import (
    REQUEST_ID_HEADER,
    RequestObservabilityMiddleware,
)
from backend.dependencies.database import get_session_factory
from backend.services.document_processing_recovery import (
    recover_stale_processing_documents,
)
from backend.services.document_processing_dispatcher import (
    document_processing_dispatch_loop,
)
from backend.repositories.document_lifecycle_repository import (
    reconcile_document_cleanup_jobs,
)
from backend.services.providers import get_qdrant_repository
from backend.services.storage import LocalStorage


configure_logging()

logger = logging.getLogger(LOGGER_NAME)


def recover_stale_processing_jobs(
    application: FastAPI | None = None,
) -> None:
    # Resolve the session-factory dependency through the app so test
    # overrides retain the same provider -> factory -> session contract.
    target_app = application or app
    session_factory_provider = target_app.dependency_overrides.get(
        get_session_factory,
        get_session_factory,
    )
    session_factory = session_factory_provider()
    db = session_factory()

    try:
        recovered = recover_stale_processing_documents(db)
        if recovered:
            logger.warning(
                "Recovered stale document processing jobs at startup",
                extra={"recovered_count": recovered},
            )
        reconcile_document_cleanup_jobs(
            db,
            get_qdrant_repository(),
            LocalStorage(settings.storage_path),
        )
    finally:
        db.close()


def _reconcile_cleanup_for_app(application: FastAPI) -> None:
    session_factory_provider = application.dependency_overrides.get(
        get_session_factory,
        get_session_factory,
    )
    db = session_factory_provider()()
    try:
        reconcile_document_cleanup_jobs(
            db,
            get_qdrant_repository(),
            LocalStorage(settings.storage_path),
        )
    finally:
        db.close()


async def _cleanup_reconciliation_loop(application: FastAPI) -> None:
    while True:
        await asyncio.sleep(30)
        try:
            await asyncio.to_thread(_reconcile_cleanup_for_app, application)
        except Exception:
            logger.exception("Periodic document cleanup reconciliation failed")


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncIterator[None]:
    recover_stale_processing_jobs(application)
    cleanup_task = asyncio.create_task(
        _cleanup_reconciliation_loop(application)
    )
    processing_stop_event = asyncio.Event()
    processing_task = None
    if settings.environment != "testing":
        processing_task = asyncio.create_task(
            document_processing_dispatch_loop(
                application,
                processing_stop_event,
            )
        )
    try:
        yield
    finally:
        if processing_task is not None:
            processing_stop_event.set()
            await processing_task
        cleanup_task.cancel()
        try:
            await cleanup_task
        except asyncio.CancelledError:
            pass


app = FastAPI(
    title="Nexora API",
    description="Secure Enterprise AI Knowledge Platform",
    version="0.1.0",
    lifespan=lifespan,
)

app.add_middleware(RequestObservabilityMiddleware)

# CORS is only enabled when explicit origins are configured. A wildcard origin
# is rejected at settings-load time in production, so this list never contains
# "*" for a production deployment.
cors_allowed_origins = settings.cors_allowed_origins

if cors_allowed_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_allowed_origins,
        allow_credentials=settings.cors_allow_credentials,
        allow_methods=["*"],
        allow_headers=["*"],
    )


@app.exception_handler(Exception)
async def internal_server_error_handler(
    request: Request,
    exc: Exception,
):
    request_id = getattr(request.state, "request_id", None)

    logger.exception(
        "Unhandled application error",
        extra={
            "request_id": request_id,
            "method": request.method,
            "path": request.url.path,
        },
    )

    headers = {}

    if request_id is not None:
        headers[REQUEST_ID_HEADER] = request_id

    return JSONResponse(
        status_code=500,
        content={"detail": "Internal server error"},
        headers=headers,
    )


register_exception_handlers(app)


@app.get("/health")
def health_check():
    return {"status": "ok"}


@app.get("/readyz")
def readiness_check():
    checks = {}

    try:
        session_factory_provider = app.dependency_overrides.get(
            get_session_factory,
            get_session_factory,
        )
        with session_factory_provider()() as db:
            db.execute(text("SELECT 1"))
        checks["postgres"] = "ok"
    except Exception:
        logger.exception("Readiness PostgreSQL check failed")
        checks["postgres"] = "unavailable"

    try:
        get_qdrant_repository().client.get_collections()
        checks["qdrant"] = "ok"
    except Exception:
        logger.exception("Readiness Qdrant check failed")
        checks["qdrant"] = "unavailable"

    if any(status != "ok" for status in checks.values()):
        return JSONResponse(
            status_code=503,
            content={"status": "not_ready", "checks": checks},
        )

    return {"status": "ready", "checks": checks}




app.include_router(api_router)


# Serve the same-origin web client when its assets are packaged with the app.
frontend_dir = Path(__file__).resolve().parent.parent / "frontend"
if frontend_dir.is_dir():
    @app.get("/", include_in_schema=False)
    def frontend_index():
        return FileResponse(frontend_dir / "index.html")

    app.mount(
        "/static",
        StaticFiles(directory=frontend_dir),
        name="frontend-static",
    )
