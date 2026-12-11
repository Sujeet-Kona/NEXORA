from datetime import datetime, timezone

from sqlalchemy.orm import Session

from backend.db.models import (
    Document,
    DocumentProcessingGeneration,
    DocumentStatus,
)


STALE_RECOVERY_REASON = (
    "Previous processing worker expired; document queued for retry"
)


def _utc_now_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _abandon_staging_generations(
    db: Session,
    document_id: int,
    organization_id: int,
    attempt_id: str | None,
) -> int:
    """Mark this stale attempt's staging generations cleanup-eligible.

    This is a SQL-only state transition. It deliberately does not delete
    vectors/chunks: a separate reconciler must perform generation-scoped,
    verified external cleanup.
    """
    if attempt_id is None:
        return 0

    return (
        db.query(DocumentProcessingGeneration)
        .filter(
            DocumentProcessingGeneration.document_id == document_id,
            DocumentProcessingGeneration.organization_id == organization_id,
            DocumentProcessingGeneration.attempt_id == attempt_id,
            DocumentProcessingGeneration.status == "staging",
            # Scope the pointer guard to this document and tenant. Without
            # these predicates the implicit Document FROM could match another
            # document (including one with a NULL active pointer) and defeat it.
            Document.id == document_id,
            Document.organization_id == organization_id,
            # A recovery sweep must never make the active generation
            # cleanup-eligible, even if its status is inconsistent.
            Document.active_generation_id.is_distinct_from(
                DocumentProcessingGeneration.id
            ),
        )
        .update(
            {DocumentProcessingGeneration.status: "abandoned"},
            synchronize_session=False,
        )
    )


def recover_stale_processing_documents(db: Session) -> int:
    """Recover only PROCESSING jobs with an explicitly expired lease.

    Lease-less rows are intentionally not reclaimed from updated_at:
    the legacy indexer has no ownership token or recurring lease heartbeat,
    so a timestamp fallback can reset a still-running external indexing job.
    Such rows require explicit administrative recovery until the legacy path
    is removed or made lease-aware.

    Document rows are locked before the attempt token is cleared. Generation
    rows are transitioned only for that document/tenant/attempt. External
    vector cleanup is deferred to a reconciler and is never performed here.
    """
    now = _utc_now_naive()

    documents = (
        db.query(Document)
        .filter(
            Document.status == DocumentStatus.PROCESSING,
            Document.processing_lease_expires_at.is_not(None),
            Document.processing_lease_expires_at <= now,
        )
        .with_for_update(skip_locked=True)
        .all()
    )

    for document in documents:
        _abandon_staging_generations(
            db,
            document.id,
            document.organization_id,
            document.processing_attempt_id,
        )
        document.status = DocumentStatus.PENDING
        document.processing_attempt_id = None
        document.processing_lease_expires_at = None
        document.failure_reason = STALE_RECOVERY_REASON

    if documents:
        db.commit()

    return len(documents)


def recover_stale_document_processing(
    db: Session,
    document_id: int,
) -> bool:
    """Reset one PROCESSING document only when its explicit lease expired.

    Lease-less legacy jobs are left untouched; updated_at is not a safe
    ownership signal while the legacy processor may still be indexing.
    """
    now = _utc_now_naive()
    document = (
        db.query(Document)
        .filter(
            Document.id == document_id,
            Document.status == DocumentStatus.PROCESSING,
            Document.processing_lease_expires_at.is_not(None),
            Document.processing_lease_expires_at <= now,
        )
        .with_for_update(skip_locked=True)
        .first()
    )
    if document is None:
        return False

    _abandon_staging_generations(
        db,
        document.id,
        document.organization_id,
        document.processing_attempt_id,
    )
    document.status = DocumentStatus.PENDING
    document.processing_attempt_id = None
    document.processing_lease_expires_at = None
    document.failure_reason = STALE_RECOVERY_REASON
    db.commit()
    return True
