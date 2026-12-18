from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.exc import IntegrityError

from backend.core.config import settings
from backend.db.models import (
    Document,
    DocumentCleanupJob,
    DocumentGenerationWriteIntent,
    DocumentProcessingGeneration,
    DocumentStatus,
)
from backend.repositories.document_generation_repository import (
    create_staging_generation,
)
from backend.repositories.document_lifecycle_repository import (
    begin_generation_write_intent,
    enqueue_document_cleanup_job,
    enqueue_generation_cleanup_job,
    enqueue_storage_cleanup_job,
    finish_generation_write_intent,
    process_document_cleanup_job,
    reconcile_document_cleanup_jobs,
)
from backend.repositories.document_repository import (
    claim_document_processing_attempt,
    create_document,
    replace_document_file,
)
from tests.document_processing_service_cases import (
    create_organization_service,
    create_user,
)


class _Vectors:
    def __init__(self):
        self.records = []
        self.fail_delete = False

    def delete_generation_chunks(self, generation_id, document_id, organization_id):
        if self.fail_delete:
            raise RuntimeError("simulated Qdrant delete failure")
        self.records = [
            row for row in self.records
            if not (
                row[0] == generation_id
                and row[2] == organization_id
                and row[3] == document_id
            )
        ]

    def count_generation_chunks(self, generation_id, document_id, organization_id):
        return sum(
            row[0] == generation_id
            and row[2] == organization_id
            and row[3] == document_id
            for row in self.records
        )

    def delete_document_chunks(self, document_id, organization_id):
        self.records = [
            row for row in self.records
            if not (row[2] == organization_id and row[3] == document_id)
        ]

    def count_legacy_document_chunks(self, document_id, organization_id):
        return 0

    def count_document_chunks(self, document_id, organization_id):
        return sum(
            row[2] == organization_id and row[3] == document_id
            for row in self.records
        )


class _Storage:
    def __init__(self):
        self.deleted = []
        self.fail_delete = False

    def delete(self, key):
        if self.fail_delete:
            raise RuntimeError("simulated storage delete failure")
        self.deleted.append(key)


def _staging_generation(db, email):
    user = create_user(db, email, "Lifecycle Cleanup Test")
    organization = create_organization_service(
        db=db,
        name=f"Lifecycle Cleanup Org {email}",
        user_id=user.id,
    )
    document = create_document(
        db=db,
        organization_id=organization.id,
        uploaded_by=user.id,
        name="lifecycle.pdf",
        storage_key=f"organizations/{organization.id}/documents/1/file.pdf",
        content_type="application/pdf",
    )
    attempt_id = claim_document_processing_attempt(db, document.id)
    assert attempt_id is not None
    generation_id = create_staging_generation(
        db, document.id, organization.id, attempt_id
    )
    assert generation_id is not None
    db.commit()
    return document, attempt_id, generation_id


def _begin_write(db, document, attempt_id, generation_id):
    intent_id = begin_generation_write_intent(
        db,
        generation_id,
        document.id,
        document.organization_id,
        attempt_id,
        settings.qdrant_request_timeout_seconds,
        settings.qdrant_write_grace_seconds,
    )
    assert intent_id is not None
    return intent_id


def test_document_deletion_waits_for_inflight_generation_write(db):
    document, attempt_id, generation_id = _staging_generation(
        db, "cleanup-inflight-write@example.com"
    )
    vectors = _Vectors()
    storage = _Storage()
    vectors.records.append(
        (generation_id, [0.1], document.organization_id, document.id, 0, 1)
    )
    write_intent_id = _begin_write(db, document, attempt_id, generation_id)

    # Simulate lease recovery: the old request remains in flight even though
    # the document is no longer PROCESSING and can now be deleted.
    document.status = DocumentStatus.PENDING
    document.processing_attempt_id = None
    document.processing_lease_expires_at = None
    db.commit()

    storage_key = document.storage_key
    cleanup_job_id = enqueue_document_cleanup_job(
        db,
        document.id,
        document.organization_id,
        [generation_id],
        storage_key,
    )
    db.delete(document)
    db.commit()

    assert process_document_cleanup_job(
        db, cleanup_job_id, vectors, storage
    ) is False
    assert len(vectors.records) == 1
    assert storage.deleted == []

    finish_generation_write_intent(
        db, write_intent_id, succeeded=True,
        uncertain_grace_seconds=settings.qdrant_write_grace_seconds,
    )
    assert process_document_cleanup_job(
        db, cleanup_job_id, vectors, storage
    ) is True

    assert vectors.records == []
    assert storage.deleted == [storage_key]
    assert db.get(Document, document.id) is None
    tombstone = db.get(DocumentCleanupJob, cleanup_job_id)
    assert tombstone is not None
    assert tombstone.status == "completed"


def test_document_cleanup_failure_is_durable_and_retryable(db):
    document, _, generation_id = _staging_generation(
        db, "cleanup-retry@example.com"
    )
    vectors = _Vectors()
    storage = _Storage()
    vectors.records.append(
        (generation_id, [0.1], document.organization_id, document.id, 0, 1)
    )
    document.status = DocumentStatus.PENDING
    document.processing_attempt_id = None
    document.processing_lease_expires_at = None
    db.commit()

    cleanup_job_id = enqueue_document_cleanup_job(
        db, document.id, document.organization_id, [generation_id],
        document.storage_key,
    )
    db.delete(document)
    db.commit()

    vectors.fail_delete = True
    assert process_document_cleanup_job(
        db, cleanup_job_id, vectors, storage
    ) is False
    job = db.get(DocumentCleanupJob, cleanup_job_id)
    assert job.status == "pending"
    assert job.attempts == 1
    assert job.last_error is not None
    assert len(vectors.records) == 1

    vectors.fail_delete = False
    job.next_attempt_at = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(seconds=1)
    db.commit()
    assert process_document_cleanup_job(
        db, cleanup_job_id, vectors, storage
    ) is True
    assert vectors.records == []
    assert storage.deleted


def test_cleanup_never_deletes_the_active_generation(db):
    document, _, generation_id = _staging_generation(
        db, "cleanup-active-generation@example.com"
    )
    generation = db.get(DocumentProcessingGeneration, generation_id)
    generation.status = "active"
    document.active_generation_id = generation_id
    document.status = DocumentStatus.READY
    document.processing_attempt_id = None
    document.processing_lease_expires_at = None
    db.commit()

    vectors = _Vectors()
    vectors.records.append(
        (generation_id, [0.1], document.organization_id, document.id, 0, 1)
    )
    job_id = enqueue_generation_cleanup_job(
        db, generation_id, document.id, document.organization_id
    )
    db.commit()

    assert process_document_cleanup_job(db, job_id, vectors, _Storage()) is False
    assert len(vectors.records) == 1
    assert db.get(DocumentCleanupJob, job_id).status == "pending"


def test_generation_cleanup_fences_later_write_intents(db):
    document, attempt_id, generation_id = _staging_generation(
        db, "cleanup-fences-late-write@example.com"
    )
    generation = db.get(DocumentProcessingGeneration, generation_id)
    generation.status = "abandoned"
    db.commit()

    vectors = _Vectors()
    vectors.records.append(
        (generation_id, [0.1], document.organization_id, document.id, 0, 1)
    )
    job_id = enqueue_generation_cleanup_job(
        db, generation_id, document.id, document.organization_id
    )
    db.commit()

    assert process_document_cleanup_job(
        db, job_id, vectors, _Storage()
    ) is True
    assert vectors.records == []
    assert generation.status == "cleaning"

    # Even if the stale worker still has the old attempt token and its lease
    # has not expired, it cannot register another external write once cleanup
    # has fenced the generation.
    assert begin_generation_write_intent(
        db,
        generation_id,
        document.id,
        document.organization_id,
        attempt_id,
        settings.qdrant_request_timeout_seconds,
        settings.qdrant_write_grace_seconds,
    ) is None


def test_reconciler_discovers_retired_generations(db):
    document, _, generation_id = _staging_generation(
        db, "cleanup-retired-generation@example.com"
    )
    generation = db.get(DocumentProcessingGeneration, generation_id)
    generation.status = "retired"
    document.status = DocumentStatus.READY
    document.active_generation_id = None
    document.processing_attempt_id = None
    document.processing_lease_expires_at = None
    db.commit()

    vectors = _Vectors()
    vectors.records.append(
        (generation_id, [0.1], document.organization_id, document.id, 0, 1)
    )
    processed = reconcile_document_cleanup_jobs(
        db, vectors, _Storage()
    )

    assert processed == 1
    assert vectors.records == []
    job = (
        db.query(DocumentCleanupJob)
        .filter(
            DocumentCleanupJob.job_type == "generation",
            DocumentCleanupJob.generation_id == generation_id,
        )
        .one()
    )
    assert job.status == "completed"


def test_write_intent_is_rejected_after_document_tombstone(db):
    document, attempt_id, generation_id = _staging_generation(
        db, "cleanup-tombstone-blocks-write@example.com"
    )
    job_id = enqueue_document_cleanup_job(
        db, document.id, document.organization_id, [generation_id],
        document.storage_key,
    )
    db.commit()

    assert begin_generation_write_intent(
        db,
        generation_id,
        document.id,
        document.organization_id,
        attempt_id,
        settings.qdrant_request_timeout_seconds,
        settings.qdrant_write_grace_seconds,
    ) is None
    assert db.get(DocumentCleanupJob, job_id) is not None

def test_uncertain_write_waits_for_grace_before_cleanup(db):
    document, attempt_id, generation_id = _staging_generation(
        db, "cleanup-uncertain-write@example.com"
    )
    vectors = _Vectors()
    storage = _Storage()
    write_intent_id = _begin_write(db, document, attempt_id, generation_id)

    document.status = DocumentStatus.PENDING
    document.processing_attempt_id = None
    document.processing_lease_expires_at = None
    db.commit()
    cleanup_job_id = enqueue_document_cleanup_job(
        db,
        document.id,
        document.organization_id,
        [generation_id],
        document.storage_key,
    )
    db.delete(document)
    db.commit()

    finish_generation_write_intent(
        db,
        write_intent_id,
        succeeded=False,
        uncertain_grace_seconds=settings.qdrant_write_grace_seconds,
    )
    assert process_document_cleanup_job(
        db, cleanup_job_id, vectors, storage
    ) is False

    intent = db.get(
        DocumentGenerationWriteIntent, write_intent_id
    )
    intent.expires_at = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(seconds=1)
    job = db.get(DocumentCleanupJob, cleanup_job_id)
    job.next_attempt_at = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(seconds=1)
    db.commit()

    assert process_document_cleanup_job(
        db, cleanup_job_id, vectors, storage
    ) is True

def test_replacement_retires_stale_staging_and_waits_for_write(db):
    document, attempt_id, generation_id = _staging_generation(
        db, "cleanup-replacement-inflight@example.com"
    )
    vectors = _Vectors()
    vectors.records.append(
        (generation_id, [0.1], document.organization_id, document.id, 0, 1)
    )
    write_intent_id = _begin_write(db, document, attempt_id, generation_id)

    # Simulate a recovered PENDING row that still carries stale attempt
    # metadata. Replacement must invalidate it and queue generation cleanup.
    document.status = DocumentStatus.PENDING
    db.commit()
    updated = replace_document_file(
        db,
        document,
        name="replacement.pdf",
        storage_key="organizations/replacement.pdf",
        file_size=123,
        content_type="application/pdf",
    )

    generation = db.get(DocumentProcessingGeneration, generation_id)
    cleanup_job = (
        db.query(DocumentCleanupJob)
        .filter(
            DocumentCleanupJob.job_type == "generation",
            DocumentCleanupJob.generation_id == generation_id,
        )
        .one()
    )
    assert updated.version == 2
    assert updated.processing_attempt_id is None
    assert updated.processing_lease_expires_at is None
    assert generation.status == "abandoned"
    assert cleanup_job.status == "pending"
    assert len(vectors.records) == 1

    assert process_document_cleanup_job(
        db, cleanup_job.id, vectors, _Storage()
    ) is False
    finish_generation_write_intent(
        db,
        write_intent_id,
        succeeded=True,
        uncertain_grace_seconds=settings.qdrant_write_grace_seconds,
    )
    assert process_document_cleanup_job(
        db, cleanup_job.id, vectors, _Storage()
    ) is True
    assert vectors.records == []

def test_superseded_file_cleanup_failure_is_durable_and_retryable(db):
    document, _, _ = _staging_generation(
        db, "cleanup-storage-retry@example.com"
    )
    storage = _Storage()
    storage.fail_delete = True
    job_id = enqueue_storage_cleanup_job(
        db,
        document.id,
        document.organization_id,
        document.storage_key,
    )
    db.commit()

    assert process_document_cleanup_job(
        db, job_id, _Vectors(), storage
    ) is False
    job = db.get(DocumentCleanupJob, job_id)
    assert job.status == "pending"
    assert job.attempts == 1
    assert job.last_error is not None

    storage.fail_delete = False
    job.next_attempt_at = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(seconds=1)
    db.commit()
    assert process_document_cleanup_job(
        db, job_id, _Vectors(), storage
    ) is True
    assert storage.deleted == [document.storage_key]

def test_cleanup_scope_indexes_reject_duplicate_generation_and_tombstone_rows(db):
    document, _, generation_id = _staging_generation(
        db, "cleanup-unique-scope@example.com"
    )
    generation_job_id = enqueue_generation_cleanup_job(
        db, generation_id, document.id, document.organization_id
    )
    db.commit()
    assert enqueue_generation_cleanup_job(
        db, generation_id, document.id, document.organization_id
    ) == generation_job_id

    tombstone_id = enqueue_document_cleanup_job(
        db, document.id, document.organization_id,
        [generation_id], document.storage_key,
    )
    db.commit()
    assert enqueue_document_cleanup_job(
        db, document.id, document.organization_id,
        [generation_id], document.storage_key,
    ) == tombstone_id

    db.add(DocumentCleanupJob(
        id="duplicate-generation-job",
        job_type="generation",
        generation_id=generation_id,
        document_id=document.id,
        organization_id=document.organization_id,
        status="pending",
        attempts=0,
        next_attempt_at=datetime.now(timezone.utc).replace(tzinfo=None),
    ))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()

    db.add(DocumentCleanupJob(
        id="duplicate-document-tombstone",
        job_type="document",
        document_id=document.id,
        organization_id=document.organization_id,
        status="pending",
        attempts=0,
        next_attempt_at=datetime.now(timezone.utc).replace(tzinfo=None),
    ))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()

