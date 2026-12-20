import asyncio
import logging

from fastapi import FastAPI

from backend.core.logging import LOGGER_NAME
from backend.db.models import Document, DocumentStatus
from backend.dependencies.database import get_session_factory
from backend.services.document_processing_recovery import (
    recover_stale_processing_documents,
)
from backend.services.document_processing_worker import (
    process_document_background,
)


logger = logging.getLogger(LOGGER_NAME)

DISPATCH_IDLE_SECONDS = 5
DISPATCH_COOLDOWN_SECONDS = 1


def dispatch_next_pending_document(application: FastAPI) -> int | None:
    """Recover expired leases and process one durable PENDING upload.

    The documents table is the durable work queue. The worker's atomic
    attempt-token claim remains the authority when multiple API processes
    poll the same pending row.
    """
    session_factory_provider = application.dependency_overrides.get(
        get_session_factory,
        get_session_factory,
    )
    session_factory = session_factory_provider()
    db = session_factory()

    try:
        recover_stale_processing_documents(db)
        pending_document_id = (
            db.query(Document.id)
            .filter(
                Document.status == DocumentStatus.PENDING,
                Document.storage_key.is_not(None),
            )
            .order_by(Document.created_at, Document.id)
            .limit(1)
            .scalar()
        )
    finally:
        db.close()

    if pending_document_id is None:
        return None

    process_document_background(pending_document_id, session_factory)
    return pending_document_id


async def document_processing_dispatch_loop(
    application: FastAPI,
    stop_event: asyncio.Event,
) -> None:
    """Poll durable pending rows and run one bounded worker per API process."""
    while not stop_event.is_set():
        try:
            dispatched_document_id = await asyncio.to_thread(
                dispatch_next_pending_document,
                application,
            )
        except Exception:
            logger.exception("Document processing dispatcher iteration failed")
            dispatched_document_id = None

        wait_seconds = (
            DISPATCH_COOLDOWN_SECONDS
            if dispatched_document_id is not None
            else DISPATCH_IDLE_SECONDS
        )
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=wait_seconds)
        except TimeoutError:
            pass
