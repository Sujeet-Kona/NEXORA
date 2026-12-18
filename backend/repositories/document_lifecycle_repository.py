"""Durable fencing and retryable cleanup for document generations.

Write intents are committed before Qdrant is called. Cleanup tombstones survive
SQL document/generation cascades and block any later write-intent acquisition.
A cleanup job waits for known in-flight writes, then performs scoped, verified,
idempotent deletes and retries failures.
"""

from datetime import datetime, timedelta, timezone
from uuid import uuid4

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.db.models import (
    Document,
    DocumentCleanupJob,
    DocumentGenerationChunk,
    DocumentGenerationWriteIntent,
    DocumentProcessingGeneration,
    DocumentStatus,
)


ACTIVE_WRITE_STATES = ("in_flight", "uncertain")
CLEANUP_GENERATION_STATES = ("abandoned", "failed", "retired")


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def begin_generation_write_intent(
    db: Session,
    generation_id: str,
    document_id: int,
    organization_id: int,
    attempt_id: str,
    request_timeout_seconds: int,
    grace_seconds: int,
) -> str | None:
    """Durably register one external write while the attempt still owns staging.

    The document row lock serializes intent creation with document deletion.
    The intent itself has no FK so it survives a later SQL cascade.
    """
    now = _now()
    document = (
        db.query(Document)
        .filter(
            Document.id == document_id,
            Document.organization_id == organization_id,
            Document.status == DocumentStatus.PROCESSING,
            Document.processing_attempt_id == attempt_id,
            Document.processing_lease_expires_at > now,
        )
        .with_for_update()
        .first()
    )
    if document is None:
        db.rollback()
        return None

    tombstone = (
        db.query(DocumentCleanupJob.id)
        .filter(
            DocumentCleanupJob.job_type == "document",
            DocumentCleanupJob.document_id == document_id,
            DocumentCleanupJob.organization_id == organization_id,
        )
        .first()
    )
    if tombstone is not None:
        db.rollback()
        return None

    generation = (
        db.query(DocumentProcessingGeneration.id)
        .filter(
            DocumentProcessingGeneration.id == generation_id,
            DocumentProcessingGeneration.document_id == document_id,
            DocumentProcessingGeneration.organization_id == organization_id,
            DocumentProcessingGeneration.attempt_id == attempt_id,
            DocumentProcessingGeneration.status == "staging",
        )
        .with_for_update()
        .first()
    )
    if generation is None:
        db.rollback()
        return None

    intent_id = str(uuid4())
    db.add(
        DocumentGenerationWriteIntent(
            id=intent_id,
            generation_id=generation_id,
            document_id=document_id,
            organization_id=organization_id,
            attempt_id=attempt_id,
            status="in_flight",
            expires_at=now + timedelta(
                seconds=request_timeout_seconds + grace_seconds
            ),
        )
    )
    db.commit()
    return intent_id


def finish_generation_write_intent(
    db: Session,
    intent_id: str,
    succeeded: bool,
    uncertain_grace_seconds: int,
) -> None:
    """Close a successful write or retain an uncertain write through a grace."""
    intent = (
        db.query(DocumentGenerationWriteIntent)
        .filter(DocumentGenerationWriteIntent.id == intent_id)
        .with_for_update()
        .first()
    )
    if intent is None:
        db.rollback()
        return

    now = _now()
    if succeeded:
        intent.status = "completed"
        intent.completed_at = now
        intent.expires_at = now
    else:
        intent.status = "uncertain"
        intent.expires_at = now + timedelta(seconds=uncertain_grace_seconds)
    db.commit()

    if succeeded:
        # Wake any cleanup job that was waiting on this generation instead of
        # forcing it to sleep until the original write-intent expiry.
        waiting_jobs = (
            db.query(DocumentCleanupJob)
            .filter(
                DocumentCleanupJob.document_id == intent.document_id,
                DocumentCleanupJob.organization_id == intent.organization_id,
                DocumentCleanupJob.status == "pending",
            )
            .all()
        )
        for job in waiting_jobs:
            if (
                job.job_type == "generation"
                and job.generation_id == intent.generation_id
            ) or (
                job.job_type == "document"
                and intent.generation_id in (job.generation_ids or [])
            ):
                job.next_attempt_at = now
        db.commit()


def enqueue_generation_cleanup_job(
    db: Session,
    generation_id: str,
    document_id: int,
    organization_id: int,
) -> str:
    """Create at most one durable cleanup job for a generation."""
    existing = (
        db.query(DocumentCleanupJob)
        .filter(
            DocumentCleanupJob.job_type == "generation",
            DocumentCleanupJob.generation_id == generation_id,
            DocumentCleanupJob.document_id == document_id,
            DocumentCleanupJob.organization_id == organization_id,
        )
        .first()
    )
    if existing is not None:
        return existing.id

    job_id = str(uuid4())
    try:
        with db.begin_nested():
            db.add(
                DocumentCleanupJob(
                    id=job_id,
                    job_type="generation",
                    generation_id=generation_id,
                    document_id=document_id,
                    organization_id=organization_id,
                    status="pending",
                    attempts=0,
                    next_attempt_at=_now(),
                )
            )
            db.flush()
    except IntegrityError:
        # A concurrent reconciler may have inserted the same scoped job.
        existing = (
            db.query(DocumentCleanupJob)
            .filter(
                DocumentCleanupJob.job_type == "generation",
                DocumentCleanupJob.generation_id == generation_id,
                DocumentCleanupJob.document_id == document_id,
                DocumentCleanupJob.organization_id == organization_id,
            )
            .first()
        )
        if existing is None:
            raise
        return existing.id
    return job_id


def enqueue_document_cleanup_job(
    db: Session,
    document_id: int,
    organization_id: int,
    generation_ids: list[str],
    storage_key: str | None,
) -> str:
    """Persist a deletion tombstone before the document row is cascaded away."""
    existing = (
        db.query(DocumentCleanupJob)
        .filter(
            DocumentCleanupJob.job_type == "document",
            DocumentCleanupJob.document_id == document_id,
            DocumentCleanupJob.organization_id == organization_id,
        )
        .first()
    )
    if existing is not None:
        return existing.id

    job_id = str(uuid4())
    db.add(
        DocumentCleanupJob(
            id=job_id,
            job_type="document",
            generation_ids=sorted(set(generation_ids)),
            document_id=document_id,
            organization_id=organization_id,
            storage_key=storage_key,
            status="pending",
            attempts=0,
            next_attempt_at=_now(),
        )
    )
    db.flush()
    return job_id


def enqueue_legacy_cleanup_job(
    db: Session,
    document_id: int,
    organization_id: int,
) -> str:
    """Queue legacy-vector cleanup after a committed document replacement."""
    job_id = str(uuid4())
    db.add(
        DocumentCleanupJob(
            id=job_id,
            job_type="legacy",
            document_id=document_id,
            organization_id=organization_id,
            status="pending",
            attempts=0,
            next_attempt_at=_now(),
        )
    )
    db.flush()
    return job_id


def enqueue_storage_cleanup_job(
    db: Session,
    document_id: int,
    organization_id: int,
    storage_key: str | None,
) -> str | None:
    """Queue deletion of a superseded file in the same transaction as replace."""
    if not storage_key:
        return None
    job_id = str(uuid4())
    db.add(
        DocumentCleanupJob(
            id=job_id,
            job_type="storage",
            document_id=document_id,
            organization_id=organization_id,
            storage_key=storage_key,
            status="pending",
            attempts=0,
            next_attempt_at=_now(),
        )
    )
    db.flush()
    return job_id


def _active_write_deadline(
    db: Session,
    generation_ids: list[str],
) -> datetime | None:
    if not generation_ids:
        return None
    now = _now()
    row = (
        db.query(DocumentGenerationWriteIntent.expires_at)
        .filter(
            DocumentGenerationWriteIntent.generation_id.in_(generation_ids),
            DocumentGenerationWriteIntent.status.in_(ACTIVE_WRITE_STATES),
            DocumentGenerationWriteIntent.expires_at > now,
        )
        .order_by(DocumentGenerationWriteIntent.expires_at.asc())
        .first()
    )
    return row.expires_at if row is not None else None


def _release_for_retry(
    db: Session,
    job: DocumentCleanupJob,
    next_attempt_at: datetime,
    error: str | None = None,
) -> None:
    job.status = "pending"
    job.next_attempt_at = next_attempt_at
    job.lease_token = None
    job.lease_expires_at = None
    if error is not None:
        job.attempts += 1
        job.last_error = error[:500]
    db.commit()


def process_document_cleanup_job(
    db: Session,
    job_id: str,
    qdrant_repository,
    storage,
    lease_seconds: int = 300,
) -> bool:
    """Claim and execute one cleanup job; failures remain durably retryable."""
    now = _now()
    job = (
        db.query(DocumentCleanupJob)
        .filter(DocumentCleanupJob.id == job_id)
        .with_for_update()
        .first()
    )
    if job is None:
        db.rollback()
        return False
    if job.status == "completed":
        db.rollback()
        return True
    if job.status == "pending" and job.next_attempt_at > now:
        db.rollback()
        return False
    if (
        job.status == "processing"
        and job.lease_expires_at is not None
        and job.lease_expires_at > now
    ):
        db.rollback()
        return False

    lease_token = str(uuid4())
    job.status = "processing"
    job.lease_token = lease_token
    job.lease_expires_at = now + timedelta(seconds=lease_seconds)
    db.commit()

    generation_ids = (
        list(job.generation_ids or [])
        if job.job_type == "document"
        else ([job.generation_id] if job.generation_id else [])
    )
    active_deadline = _active_write_deadline(db, generation_ids)
    if active_deadline is not None:
        current = (
            db.query(DocumentCleanupJob)
            .filter(
                DocumentCleanupJob.id == job_id,
                DocumentCleanupJob.lease_token == lease_token,
            )
            .with_for_update()
            .first()
        )
        if current is not None:
            _release_for_retry(db, current, active_deadline)
        else:
            db.rollback()
        return False

    try:
        if job.job_type == "generation":
            # Write-intent creation and cleanup use the same document-row lock.
            # While holding it, recheck in-flight writes and durably move the
            # generation out of "staging" before the external delete. A worker
            # waiting to register a write intent will then observe "cleaning"
            # and be rejected by begin_generation_write_intent.
            document = (
                db.query(Document)
                .filter(
                    Document.id == job.document_id,
                    Document.organization_id == job.organization_id,
                )
                .with_for_update()
                .first()
            )
            if (
                document is not None
                and document.active_generation_id == job.generation_id
            ):
                raise RuntimeError("Refusing to clean the active generation")

            generation = (
                db.query(DocumentProcessingGeneration)
                .filter(
                    DocumentProcessingGeneration.id == job.generation_id,
                    DocumentProcessingGeneration.document_id == job.document_id,
                    DocumentProcessingGeneration.organization_id == job.organization_id,
                )
                .with_for_update()
                .first()
            )
            # The document may already be deleted; its durable document cleanup
            # job owns that case. A generation job can still safely clean the
            # scoped vector namespace when the SQL generation row is absent.
            if generation is not None:
                if generation.status not in CLEANUP_GENERATION_STATES and generation.status != "cleaning":
                    raise RuntimeError(
                        f"Refusing to clean generation in state {generation.status}"
                    )

            # This second check must happen after taking the same document lock
            # used by begin_generation_write_intent. The earlier optimistic
            # check alone leaves a race where a worker registers a write after
            # the check but before cleanup starts.
            active_deadline = _active_write_deadline(db, [job.generation_id])
            if active_deadline is not None:
                current = (
                    db.query(DocumentCleanupJob)
                    .filter(
                        DocumentCleanupJob.id == job_id,
                        DocumentCleanupJob.lease_token == lease_token,
                    )
                    .with_for_update()
                    .first()
                )
                if current is not None:
                    _release_for_retry(db, current, active_deadline)
                else:
                    db.rollback()
                return False

            if generation is not None:
                generation.status = "cleaning"
                db.flush()

            qdrant_repository.delete_generation_chunks(
                generation_id=job.generation_id,
                document_id=job.document_id,
                organization_id=job.organization_id,
            )
            remaining = qdrant_repository.count_generation_chunks(
                generation_id=job.generation_id,
                document_id=job.document_id,
                organization_id=job.organization_id,
            )
            if remaining != 0:
                raise RuntimeError(
                    f"Generation cleanup left {remaining} Qdrant vectors"
                )
            (
                db.query(DocumentGenerationChunk)
                .filter(
                    DocumentGenerationChunk.generation_id == job.generation_id,
                    DocumentGenerationChunk.document_id == job.document_id,
                    DocumentGenerationChunk.organization_id == job.organization_id,
                )
                .delete(synchronize_session=False)
            )
        elif job.job_type == "document":
            for generation_id in generation_ids:
                qdrant_repository.delete_generation_chunks(
                    generation_id=generation_id,
                    document_id=job.document_id,
                    organization_id=job.organization_id,
                )
                remaining = qdrant_repository.count_generation_chunks(
                    generation_id=generation_id,
                    document_id=job.document_id,
                    organization_id=job.organization_id,
                )
                if remaining != 0:
                    raise RuntimeError(
                        f"Document cleanup left {remaining} vectors "
                        f"for generation {generation_id}"
                    )
            qdrant_repository.delete_document_chunks(
                document_id=job.document_id,
                organization_id=job.organization_id,
            )
            remaining_document_vectors = qdrant_repository.count_document_chunks(
                document_id=job.document_id,
                organization_id=job.organization_id,
            )
            if remaining_document_vectors != 0:
                raise RuntimeError(
                    f"Document cleanup left {remaining_document_vectors} vectors"
                )
            if job.storage_key:
                storage.delete(job.storage_key)
        elif job.job_type == "legacy":
            qdrant_repository.delete_legacy_document_chunks(
                document_id=job.document_id,
                organization_id=job.organization_id,
            )
            remaining = qdrant_repository.count_legacy_document_chunks(
                document_id=job.document_id,
                organization_id=job.organization_id,
            )
            if remaining != 0:
                raise RuntimeError(
                    f"Legacy cleanup left {remaining} Qdrant vectors"
                )
        elif job.job_type == "storage":
            if job.storage_key:
                storage.delete(job.storage_key)
        else:
            raise RuntimeError(f"Unknown cleanup job type: {job.job_type}")

        current = (
            db.query(DocumentCleanupJob)
            .filter(
                DocumentCleanupJob.id == job_id,
                DocumentCleanupJob.lease_token == lease_token,
            )
            .with_for_update()
            .first()
        )
        if current is None:
            db.rollback()
            return False
        current.status = "completed"
        current.lease_token = None
        current.lease_expires_at = None
        current.last_error = None
        current.updated_at = _now()
        db.commit()
        return True
    except Exception as exc:
        db.rollback()
        current = (
            db.query(DocumentCleanupJob)
            .filter(
                DocumentCleanupJob.id == job_id,
                DocumentCleanupJob.lease_token == lease_token,
            )
            .with_for_update()
            .first()
        )
        if current is not None:
            delay = min(3600, 2 ** min(current.attempts + 1, 12))
            _release_for_retry(
                db,
                current,
                _now() + timedelta(seconds=delay),
                str(exc),
            )
        else:
            db.rollback()
        return False


def reconcile_document_cleanup_jobs(
    db: Session,
    qdrant_repository,
    storage,
    limit: int = 100,
) -> int:
    """Discover retired/failed/abandoned generations and retry due cleanup jobs."""
    candidates = (
        db.query(DocumentProcessingGeneration)
        .join(
            Document,
            Document.id == DocumentProcessingGeneration.document_id,
        )
        .filter(
            DocumentProcessingGeneration.status.in_(CLEANUP_GENERATION_STATES),
            Document.organization_id == DocumentProcessingGeneration.organization_id,
            Document.active_generation_id.is_distinct_from(
                DocumentProcessingGeneration.id
            ),
        )
        .order_by(
            DocumentProcessingGeneration.created_at.asc(),
            DocumentProcessingGeneration.id.asc(),
        )
        .limit(limit)
        .all()
    )
    for generation in candidates:
        enqueue_generation_cleanup_job(
            db,
            generation.id,
            generation.document_id,
            generation.organization_id,
        )
    db.commit()

    now = _now()
    due_ids = [
        row.id
        for row in (
            db.query(DocumentCleanupJob.id)
            .filter(
                DocumentCleanupJob.status != "completed",
                DocumentCleanupJob.next_attempt_at <= now,
                (
                    DocumentCleanupJob.lease_expires_at.is_(None)
                    | (DocumentCleanupJob.lease_expires_at <= now)
                ),
            )
            .order_by(
                DocumentCleanupJob.next_attempt_at.asc(),
                DocumentCleanupJob.created_at.asc(),
            )
            .limit(limit)
            .all()
        )
    ]
    processed = 0
    for job_id in due_ids:
        process_document_cleanup_job(
            db, job_id, qdrant_repository, storage
        )
        processed += 1
    return processed
