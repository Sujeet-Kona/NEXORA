import logging
from collections.abc import Callable

from sqlalchemy.orm import Session

from backend.core.logging import LOGGER_NAME
from backend.services.document_processing_recovery import (
    recover_stale_document_processing,
)
from backend.services.providers import (
    get_embedding_service,
    get_qdrant_repository,
)
from backend.services.document_generation_processing_service import process_document_generation
from backend.repositories.document_lifecycle_repository import (
    reconcile_document_cleanup_jobs,
)
from backend.core.config import settings
from backend.services.storage import LocalStorage


logger = logging.getLogger(LOGGER_NAME)


def process_document_background(
    document_id: int,
    session_factory: Callable[[], Session],
) -> None:
    db = session_factory()

    try:
        recovered = recover_stale_document_processing(
            db=db,
            document_id=document_id,
        )

        if recovered:
            logger.warning(
                "Recovered stale document processing job",
                extra={"document_id": document_id},
            )

        qdrant_repository = get_qdrant_repository()
        process_document_generation(
            db=db,
            document_id=document_id,
            embedding_service=get_embedding_service(),
            qdrant_repository=qdrant_repository,
        )
        reconcile_document_cleanup_jobs(
            db,
            qdrant_repository,
            LocalStorage(settings.storage_path),
        )
    except Exception:
        logger.exception(
            "Background document processing failed",
            extra={"document_id": document_id},
        )
    finally:
        db.close()
