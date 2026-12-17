from datetime import datetime, timezone

from sqlalchemy.orm import Session

from backend.core.exceptions import (
    DocumentUploadFailedError,
    InvalidDocumentStatusTransitionError,
)
from backend.db.models import (
    Document,
    DocumentProcessingGeneration,
    DocumentStatus,
)


def create_document(
    db: Session,
    organization_id: int,
    uploaded_by: int,
    name: str,
    storage_key: str | None = None,
    file_size: int | None = None,
    content_type: str | None = None,
) -> Document:
    document = Document(
        organization_id=organization_id,
        uploaded_by=uploaded_by,
        name=name,
        storage_key=storage_key,
        file_size=file_size,
        content_type=content_type,
        status=DocumentStatus.PENDING,
    )

    db.add(document)
    db.commit()
    db.refresh(document)

    return document


def create_document_pending(
    db: Session,
    organization_id: int,
    uploaded_by: int,
    name: str,
) -> Document:
    document = Document(
        organization_id=organization_id,
        uploaded_by=uploaded_by,
        name=name,
        status=DocumentStatus.PENDING,
    )

    db.add(document)
    db.flush()

    return document


def finalize_document_upload(
    db: Session,
    document: Document,
    storage_key: str,
    file_size: int,
    content_type: str,
) -> Document:
    document.storage_key = storage_key
    document.file_size = file_size
    document.content_type = content_type

    db.commit()
    db.refresh(document)

    return document


def get_document_by_id(
    db: Session,
    document_id: int,
    organization_id: int,
) -> Document | None:
    return (
        db.query(Document)
        .filter(
            Document.id == document_id,
            Document.organization_id == organization_id,
        )
        .first()
    )


def get_document_by_id_for_update(
    db: Session,
    document_id: int,
    organization_id: int,
) -> Document | None:
    """Load an organization-scoped document while claiming its DB row."""
    return (
        db.query(Document)
        .filter(
            Document.id == document_id,
            Document.organization_id == organization_id,
        )
        .with_for_update()
        .first()
    )


def get_documents_for_organization(
    db: Session,
    organization_id: int,
    limit: int,
    offset: int,
) -> list[Document]:
    return (
        db.query(Document)
        .filter(
            Document.organization_id == organization_id,
        )
        .order_by(Document.id)
        .offset(offset)
        .limit(limit)
        .all()
    )


def get_document_names(
    db: Session,
    document_ids: list[int],
    organization_id: int,
) -> dict[int, str]:
    if not document_ids:
        return {}

    rows = (
        db.query(
            Document.id,
            Document.name,
        )
        .filter(
            Document.id.in_(document_ids),
            Document.organization_id == organization_id,
        )
        .all()
    )

    return {
        document_id: name
        for document_id, name in rows
    }


def update_document_status(
    db: Session,
    document: Document,
    status: DocumentStatus,
) -> Document:
    document.status = status
    db.commit()
    db.refresh(document)

    return document


def update_document_failure(
    db: Session,
    document: Document,
    failure_reason: str,
) -> Document:
    document.status = DocumentStatus.FAILED
    document.failure_reason = failure_reason

    db.commit()
    db.refresh(document)

    return document


def update_document_extraction_stats(
    db: Session,
    document: Document,
    page_count: int,
    word_count: int,
    character_count: int,
) -> Document:
    document.page_count = page_count
    document.word_count = word_count
    document.character_count = character_count

    db.flush()

    return document


def replace_document_file(
    db: Session,
    document: Document,
    name: str,
    storage_key: str,
    file_size: int,
    content_type: str,
) -> Document:
    # Re-read under a PostgreSQL row lock. The caller may have loaded a stale
    # ORM object while background processing concurrently changed the status.
    # Locking here makes the PROCESSING check authoritative at the mutation
    # point and serializes replacement with the processing claim.
    locked_document = get_document_by_id_for_update(
        db=db,
        document_id=document.id,
        organization_id=document.organization_id,
    )

    if not locked_document:
        raise DocumentUploadFailedError(
            "Document no longer exists"
        )

    if locked_document.status == DocumentStatus.PROCESSING:
        raise DocumentUploadFailedError(
            "Document cannot be replaced while it is processing"
        )

    # A non-PROCESSING document cannot have a valid staging owner. Retire
    # any leftover staging generations before replacing the file/version.
    # Their durable cleanup jobs wait for any already-issued Qdrant writes.
    from backend.repositories.document_lifecycle_repository import (
        enqueue_generation_cleanup_job,
    )

    stale_staging_generations = (
        db.query(DocumentProcessingGeneration)
        .filter(
            DocumentProcessingGeneration.document_id == locked_document.id,
            DocumentProcessingGeneration.organization_id
            == locked_document.organization_id,
            DocumentProcessingGeneration.status == "staging",
            DocumentProcessingGeneration.id.is_distinct_from(
                locked_document.active_generation_id
            ),
        )
        .with_for_update()
        .all()
    )
    for generation in stale_staging_generations:
        generation.status = "abandoned"
        enqueue_generation_cleanup_job(
            db,
            generation.id,
            locked_document.id,
            locked_document.organization_id,
        )

    locked_document.name = name
    locked_document.storage_key = storage_key
    locked_document.file_size = file_size
    locked_document.content_type = content_type
    locked_document.version = locked_document.version + 1
    locked_document.status = DocumentStatus.PENDING
    locked_document.processing_attempt_id = None
    locked_document.processing_lease_expires_at = None
    locked_document.failure_reason = None

    db.commit()
    db.refresh(locked_document)

    return locked_document


def delete_document(
    db: Session,
    document: Document,
) -> None:
    # Deletion must claim the same row used by the processing worker. Without
    # this lock, a delete could race with indexing and leave orphaned vectors.
    locked_document = (
        db.query(Document)
        .filter(Document.id == document.id)
        .with_for_update()
        .first()
    )

    if not locked_document:
        return

    if locked_document.status == DocumentStatus.PROCESSING:
        raise InvalidDocumentStatusTransitionError(
            "Document cannot be deleted while it is processing"
        )

    db.delete(locked_document)
    db.commit()


def get_document_by_id_unscoped(
    db: Session,
    document_id: int,
) -> Document | None:
    # Processing uses this lookup as the claim point for BackgroundTasks.
    # PostgreSQL's row lock makes the PENDING/FAILED -> PROCESSING transition
    # safe when duplicate workers race for the same document.
    return (
        db.query(Document)
        .filter(
            Document.id == document_id,
        )
        .with_for_update()
        .first()
    )



def claim_document_processing_attempt(
    db: Session,
    document_id: int,
    lease_seconds: int = 1800,
) -> str | None:
    """Atomically claim a PENDING document for one processing attempt.

    Returns the attempt token when this call owns the claim, or None when
    another worker or a state transition already claimed the document.
    """
    from datetime import datetime, timedelta, timezone
    from uuid import uuid4

    if lease_seconds <= 0:
        raise ValueError("lease_seconds must be positive")

    attempt_id = str(uuid4())
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    lease_expires_at = now + timedelta(seconds=lease_seconds)

    claimed_attempt = (
        db.query(Document)
        .filter(
            Document.id == document_id,
            Document.status == DocumentStatus.PENDING,
        )
        .update(
            {
                Document.status: DocumentStatus.PROCESSING,
                Document.failure_reason: None,
                Document.processing_attempt_id: attempt_id,
                Document.processing_lease_expires_at: lease_expires_at,
                Document.updated_at: now,
            },
            synchronize_session=False,
        )
    )

    if claimed_attempt != 1:
        db.rollback()
        return None

    db.commit()
    return attempt_id



def processing_attempt_is_owner(
    db: Session,
    document_id: int,
    attempt_id: str,
) -> bool:
    """Return whether the token still owns the active PROCESSING row."""
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    return (
        db.query(Document.id)
        .filter(
            Document.id == document_id,
            Document.status == DocumentStatus.PROCESSING,
            Document.processing_attempt_id == attempt_id,
            Document.processing_lease_expires_at > now,
        )
        .first()
        is not None
    )


def renew_document_processing_lease(
    db: Session,
    document_id: int,
    attempt_id: str,
    lease_seconds: int = 1800,
) -> bool:
    """Extend a lease only when the supplied attempt still owns the row."""
    from datetime import datetime, timedelta, timezone

    if lease_seconds <= 0:
        raise ValueError("lease_seconds must be positive")

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    updated = (
        db.query(Document)
        .filter(
            Document.id == document_id,
            Document.status == DocumentStatus.PROCESSING,
            Document.processing_attempt_id == attempt_id,
            Document.processing_lease_expires_at > now,
        )
        .update(
            {
                Document.processing_lease_expires_at: now
                + timedelta(seconds=lease_seconds),
                Document.updated_at: now,
            },
            synchronize_session=False,
        )
    )
    if updated != 1:
        db.rollback()
        return False

    db.commit()
    return True


def finalize_document_processing_attempt(
    db: Session,
    document_id: int,
    attempt_id: str,
    status: DocumentStatus,
    failure_reason: str | None = None,
) -> bool:
    """Finalize a processing attempt only if its ownership token is current."""
    if status not in (DocumentStatus.READY, DocumentStatus.FAILED):
        raise ValueError("final status must be READY or FAILED")

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    updated = (
        db.query(Document)
        .filter(
            Document.id == document_id,
            Document.status == DocumentStatus.PROCESSING,
            Document.processing_attempt_id == attempt_id,
            Document.processing_lease_expires_at > now,
        )
        .update(
            {
                Document.status: status,
                Document.failure_reason: failure_reason,
                Document.processing_attempt_id: None,
                Document.processing_lease_expires_at: None,
            },
            synchronize_session=False,
        )
    )
    if updated != 1:
        db.rollback()
        return False

    db.commit()
    return True
