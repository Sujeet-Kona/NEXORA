import logging

from sqlalchemy.orm import Session

from backend.core.config import settings
from backend.core.exceptions import (
    DocumentDeletionFailedError,
    DocumentNotFoundError,
    DocumentUploadFailedError,
    InvalidDocumentStatusTransitionError,
    InvalidDocumentUploadError,
    OrganizationAccessDeniedError,
    OrganizationMembershipRequiredError,
    OrganizationNotFoundError,
)
from backend.core.logging import LOGGER_NAME
from backend.db.models import (
    AuditAction,
    Document,
    DocumentProcessingGeneration,
    DocumentStatus,
    OrganizationRole,
    User,
)
from backend.repositories.document_chunk_repository import (
    delete_chunks_for_document,
)
from backend.repositories.document_repository import (
    create_document,
    create_document_pending,
    delete_document,
    finalize_document_upload,
    get_document_by_id,
    get_document_by_id_for_update,
    get_documents_for_organization,
    replace_document_file,
    update_document_status,
)
from backend.repositories.organization_repository import (
    get_membership,
    get_organization_by_id,
)
from backend.repositories.qdrant_repository import QdrantRepository
from backend.repositories.document_lifecycle_repository import (
    enqueue_document_cleanup_job,
    enqueue_generation_cleanup_job,
    enqueue_legacy_cleanup_job,
    enqueue_storage_cleanup_job,
    process_document_cleanup_job,
)
from backend.services.audit_service import record_audit_event
from backend.services.bm25_service import invalidate_bm25_index
from backend.services.query_normalization_service import invalidate_query_vocabulary
from backend.services.storage import LocalStorage


logger = logging.getLogger(LOGGER_NAME)


MAX_FILENAME_BYTES = 200

ALLOWED_CONTENT_TYPES = {
    "application/pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}

ALLOWED_STATUS_TRANSITIONS = {
    DocumentStatus.PENDING: {
        DocumentStatus.FAILED,
    },
    DocumentStatus.PROCESSING: {
        DocumentStatus.FAILED,
        # Explicit recovery path for a crashed BackgroundTask. The startup
        # recovery service uses the same transition after a stale lease.
        DocumentStatus.PENDING,
    },
    DocumentStatus.READY: set(),
    DocumentStatus.FAILED: {
        DocumentStatus.PENDING,
    },
}


def _get_organization_membership(
    db: Session,
    organization_id: int,
    user_id: int,
):
    membership = get_membership(
        db=db,
        organization_id=organization_id,
        user_id=user_id,
    )

    if not membership:
        raise OrganizationMembershipRequiredError(
            "Organization membership required"
        )

    return membership


def _require_admin_or_owner(
    membership,
) -> None:
    if membership.role not in {
        OrganizationRole.ADMIN,
        OrganizationRole.OWNER,
    }:
        raise OrganizationAccessDeniedError(
            "Organization admin access required"
        )


def _validate_upload(
    filename: str,
    content: bytes,
    content_type: str | None,
) -> str:
    safe_name = filename.strip()

    if not safe_name:
        raise InvalidDocumentUploadError("Filename cannot be empty")

    if len(safe_name.encode("utf-8")) > MAX_FILENAME_BYTES:
        raise InvalidDocumentUploadError("Filename is too long")

    if len(content) == 0:
        raise InvalidDocumentUploadError("Uploaded file is empty")

    if len(content) > settings.max_upload_size_bytes:
        raise InvalidDocumentUploadError(
            "Uploaded file exceeds the maximum allowed size"
        )

    if content_type not in ALLOWED_CONTENT_TYPES:
        raise InvalidDocumentUploadError("Unsupported document type")

    if content_type == "application/pdf" and not content.startswith(b"%PDF-"):
        raise InvalidDocumentUploadError(
            "Uploaded content is not a valid PDF"
        )

    if (
        content_type
        == "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        and not content.startswith(b"PK")
    ):
        raise InvalidDocumentUploadError(
            "Uploaded content is not a valid DOCX file"
        )

    return safe_name


def _validate_status_transition(
    current_status: DocumentStatus,
    new_status: DocumentStatus,
) -> None:
    if new_status == current_status:
        return

    allowed = ALLOWED_STATUS_TRANSITIONS.get(
        DocumentStatus(current_status),
        set(),
    )

    if new_status not in allowed:
        raise InvalidDocumentStatusTransitionError(
            f"Cannot change document status from '{current_status}' to '{new_status}'"
        )


def create_document_service(
    db: Session,
    organization_id: int,
    name: str,
    current_user: User,
) -> Document:
    organization = get_organization_by_id(db, organization_id)

    if not organization:
        raise OrganizationNotFoundError("Organization not found")

    _get_organization_membership(
        db=db,
        organization_id=organization_id,
        user_id=current_user.id,
    )

    return create_document(
        db=db,
        organization_id=organization_id,
        uploaded_by=current_user.id,
        name=name.strip(),
        storage_key=None,
        file_size=None,
        content_type=None,
    )


def upload_document_service(
    db: Session,
    organization_id: int,
    filename: str,
    content: bytes,
    content_type: str | None,
    current_user: User,
) -> Document:
    organization = get_organization_by_id(db, organization_id)

    if not organization:
        raise OrganizationNotFoundError("Organization not found")

    _get_organization_membership(
        db=db,
        organization_id=organization_id,
        user_id=current_user.id,
    )

    safe_name = _validate_upload(filename, content, content_type)
    storage = LocalStorage(settings.storage_path)

    document = create_document_pending(
        db=db,
        organization_id=organization_id,
        uploaded_by=current_user.id,
        name=safe_name,
    )

    storage_key = None

    try:
        storage_key = storage.save(
            organization_id=organization_id,
            document_id=document.id,
            filename=safe_name,
            content=content,
        )

        finalized = finalize_document_upload(
            db=db,
            document=document,
            storage_key=storage_key,
            file_size=len(content),
            content_type=content_type,
        )

        record_audit_event(
            db,
            organization_id=organization_id,
            actor_user_id=current_user.id,
            action=AuditAction.DOCUMENT_UPLOADED,
            resource_type="document",
            resource_id=finalized.id,
            details={
                "version": finalized.version,
                "file_size": finalized.file_size,
                "content_type": finalized.content_type,
            },
        )

        return finalized

    except Exception as exc:
        db.rollback()
        if storage_key:
            try:
                storage.delete(storage_key)
            except Exception:
                # The initial-upload path must be just as crash-safe as
                # version replacement: retain a durable retry if rollback
                # cleanup cannot remove the newly written file.
                db.rollback()
                try:
                    orphan_job_id = enqueue_storage_cleanup_job(
                        db,
                        document.id,
                        document.organization_id,
                        storage_key,
                    )
                    db.commit()
                    logger.warning(
                        "Unreferenced initial-upload file queued for cleanup",
                        extra={
                            "document_id": document.id,
                            "cleanup_job_id": orphan_job_id,
                        },
                        exc_info=True,
                    )
                except Exception:
                    db.rollback()
                    logger.exception(
                        "Could not persist cleanup for an unreferenced initial upload",
                        extra={"document_id": document.id},
                    )
        raise DocumentUploadFailedError("Document upload failed") from exc


def upload_document_version_service(
    db: Session,
    organization_id: int,
    document_id: int,
    filename: str,
    content: bytes,
    content_type: str | None,
    current_user: User,
    qdrant_repository: QdrantRepository,
) -> Document:
    organization = get_organization_by_id(db, organization_id)

    if not organization:
        raise OrganizationNotFoundError("Organization not found")

    membership = _get_organization_membership(
        db=db,
        organization_id=organization_id,
        user_id=current_user.id,
    )
    _require_admin_or_owner(membership)

    # Hold the document row lock while replacing SQL/file metadata and
    # persisting cleanup jobs. Legacy vectors and the superseded file are
    # removed after commit; active generation vectors remain available until
    # the replacement generation is promoted.
    document = get_document_by_id_for_update(
        db=db,
        document_id=document_id,
        organization_id=organization_id,
    )

    if not document:
        raise DocumentNotFoundError("Document not found")

    if document.status == DocumentStatus.PROCESSING:
        raise DocumentUploadFailedError(
            "Document cannot be replaced while it is processing"
        )

    safe_name = _validate_upload(filename, content, content_type)
    storage = LocalStorage(settings.storage_path)
    previous_storage_key = document.storage_key
    new_storage_key = None
    legacy_cleanup_job_id = None
    storage_cleanup_job_id = None

    try:
        new_storage_key = storage.save(
            organization_id=organization_id,
            document_id=document.id,
            filename=safe_name,
            content=content,
        )

        delete_chunks_for_document(
            db=db,
            document_id=document.id,
            organization_id=document.organization_id,
        )

        # Persist external cleanup intents in the same transaction as the
        # document-version update. A Qdrant/filesystem outage must not leave
        # SQL committed with an untracked external artifact.
        legacy_cleanup_job_id = enqueue_legacy_cleanup_job(
            db, document.id, document.organization_id
        )
        storage_cleanup_job_id = enqueue_storage_cleanup_job(
            db,
            document.id,
            document.organization_id,
            previous_storage_key,
        )

        updated_document = replace_document_file(
            db=db,
            document=document,
            name=safe_name,
            storage_key=new_storage_key,
            file_size=len(content),
            content_type=content_type,
        )

    except Exception as exc:
        db.rollback()
        if new_storage_key:
            try:
                storage.delete(new_storage_key)
            except Exception:
                # If rollback cleanup also fails, persist an orphan-file job
                # outside the failed replacement transaction.
                db.rollback()
                try:
                    orphan_job_id = enqueue_storage_cleanup_job(
                        db,
                        document.id,
                        document.organization_id,
                        new_storage_key,
                    )
                    db.commit()
                    logger.warning(
                        "Unreferenced replacement file queued for cleanup",
                        extra={
                            "document_id": document.id,
                            "cleanup_job_id": orphan_job_id,
                        },
                        exc_info=True,
                    )
                except Exception:
                    db.rollback()
                    logger.exception(
                        "Could not persist cleanup for an unreferenced upload",
                        extra={"document_id": document.id},
                    )
        raise DocumentUploadFailedError("Document upload failed") from exc

    for cleanup_job_id in (legacy_cleanup_job_id, storage_cleanup_job_id):
        if cleanup_job_id is None:
            continue
        try:
            cleaned = process_document_cleanup_job(
                db,
                cleanup_job_id,
                qdrant_repository,
                storage,
            )
        except Exception:
            db.rollback()
            logger.exception(
                "Document replacement cleanup runner failed",
                extra={
                    "document_id": document.id,
                    "cleanup_job_id": cleanup_job_id,
                },
            )
            cleaned = False
        if not cleaned:
            logger.warning(
                "Document replacement cleanup deferred or will be retried",
                extra={
                    "document_id": document.id,
                    "cleanup_job_id": cleanup_job_id,
                },
            )

    invalidate_bm25_index(organization_id)
    invalidate_query_vocabulary(organization_id)

    record_audit_event(
        db,
        organization_id=organization_id,
        actor_user_id=current_user.id,
        action=AuditAction.DOCUMENT_VERSION_REPLACED,
        resource_type="document",
        resource_id=updated_document.id,
        details={
            "version": updated_document.version,
            "file_size": updated_document.file_size,
            "content_type": updated_document.content_type,
        },
    )

    return updated_document


def get_document_service(
    db: Session,
    organization_id: int,
    document_id: int,
    current_user: User,
) -> Document:
    organization = get_organization_by_id(db, organization_id)

    if not organization:
        raise OrganizationNotFoundError("Organization not found")

    _get_organization_membership(
        db=db,
        organization_id=organization_id,
        user_id=current_user.id,
    )

    document = get_document_by_id(
        db=db,
        document_id=document_id,
        organization_id=organization_id,
    )

    if not document:
        raise DocumentNotFoundError("Document not found")

    return document


def list_documents_service(
    db: Session,
    organization_id: int,
    current_user: User,
    limit: int,
    offset: int,
) -> list[Document]:
    organization = get_organization_by_id(db, organization_id)

    if not organization:
        raise OrganizationNotFoundError("Organization not found")

    _get_organization_membership(
        db=db,
        organization_id=organization_id,
        user_id=current_user.id,
    )

    return get_documents_for_organization(
        db=db,
        organization_id=organization_id,
        limit=limit,
        offset=offset,
    )


def update_document_status_service(
    db: Session,
    organization_id: int,
    document_id: int,
    status: DocumentStatus,
    current_user: User,
) -> Document:
    organization = get_organization_by_id(db, organization_id)

    if not organization:
        raise OrganizationNotFoundError("Organization not found")

    membership = _get_organization_membership(
        db=db,
        organization_id=organization_id,
        user_id=current_user.id,
    )
    _require_admin_or_owner(membership)

    # Validate against the current status while holding the same row lock
    # used by processing claims and other lifecycle mutations. A plain read here
    # could authorize a transition based on a stale status under concurrency.
    document = get_document_by_id_for_update(
        db=db,
        document_id=document_id,
        organization_id=organization_id,
    )

    if not document:
        raise DocumentNotFoundError("Document not found")

    _validate_status_transition(
        current_status=document.status,
        new_status=status,
    )

    # PROCESSING and READY are worker-owned states. The admin API cannot
    # manufacture PROCESSING without an attempt token/lease or mark READY
    # without generation promotion. Admin recovery out of PROCESSING must
    # invalidate the old worker's ownership metadata.
    if document.status == DocumentStatus.PROCESSING:
        # Admin recovery invalidates the current attempt. Abandon only that
        # attempt's inactive staging generations in this same SQL transaction,
        # before update_document_status commits the status/token change.
        old_attempt_id = document.processing_attempt_id
        if old_attempt_id is not None:
            stale_generations = (
                db.query(DocumentProcessingGeneration)
                .filter(
                    DocumentProcessingGeneration.document_id == document.id,
                    DocumentProcessingGeneration.organization_id
                    == document.organization_id,
                    DocumentProcessingGeneration.attempt_id == old_attempt_id,
                    DocumentProcessingGeneration.status == "staging",
                    DocumentProcessingGeneration.id.is_distinct_from(
                        document.active_generation_id
                    ),
                )
                .with_for_update()
                .all()
            )
            for generation in stale_generations:
                generation.status = "abandoned"
                enqueue_generation_cleanup_job(
                    db,
                    generation.id,
                    document.id,
                    document.organization_id,
                )
        document.processing_attempt_id = None
        document.processing_lease_expires_at = None

    updated_document = update_document_status(
        db=db,
        document=document,
        status=status,
    )

    invalidate_bm25_index(organization_id)
    invalidate_query_vocabulary(organization_id)

    record_audit_event(
        db,
        organization_id=organization_id,
        actor_user_id=current_user.id,
        action=AuditAction.DOCUMENT_STATUS_CHANGED,
        resource_type="document",
        resource_id=updated_document.id,
        details={"status": str(updated_document.status)},
    )

    return updated_document


def delete_document_service(
    db: Session,
    organization_id: int,
    document_id: int,
    current_user: User,
    qdrant_repository: QdrantRepository,
) -> None:
    organization = get_organization_by_id(db, organization_id)

    if not organization:
        raise OrganizationNotFoundError("Organization not found")

    membership = _get_organization_membership(
        db=db,
        organization_id=organization_id,
        user_id=current_user.id,
    )
    _require_admin_or_owner(membership)

    # Lock the row while capturing generation scope and committing the
    # tombstone with SQL deletion. The tombstone then blocks all later writes;
    # physical Qdrant/file cleanup runs from the durable job.
    document = get_document_by_id_for_update(
        db=db,
        document_id=document_id,
        organization_id=organization_id,
    )

    if not document:
        raise DocumentNotFoundError("Document not found")

    if document.status == DocumentStatus.PROCESSING:
        raise DocumentDeletionFailedError(
            "Document cannot be deleted while it is processing"
        )

    storage = LocalStorage(settings.storage_path)
    storage_key = document.storage_key
    generation_ids = [
        row.id
        for row in (
            db.query(DocumentProcessingGeneration.id)
            .filter(
                DocumentProcessingGeneration.document_id == document.id,
                DocumentProcessingGeneration.organization_id == document.organization_id,
            )
            .order_by(DocumentProcessingGeneration.id.asc())
            .all()
        )
    ]

    # Persist the tombstone and all external cleanup scope in the same SQL
    # transaction as document deletion. The job has no FK and survives cascades.
    cleanup_job_id = enqueue_document_cleanup_job(
        db,
        document.id,
        document.organization_id,
        generation_ids,
        storage_key,
    )
    delete_document(db=db, document=document)

    # Best-effort immediate execution. If an upsert is still in flight, or any
    # external cleanup fails, the durable job remains pending for reconciliation.
    try:
        cleaned = process_document_cleanup_job(
            db,
            cleanup_job_id,
            qdrant_repository,
            storage,
        )
    except Exception:
        db.rollback()
        logger.exception(
            "Document deletion cleanup runner failed",
            extra={"document_id": document_id, "cleanup_job_id": cleanup_job_id},
        )
        cleaned = False
    if not cleaned:
        logger.warning(
            "Document deletion cleanup deferred or will be retried",
            extra={"document_id": document_id, "cleanup_job_id": cleanup_job_id},
        )

    invalidate_bm25_index(organization_id)
    invalidate_query_vocabulary(organization_id)

    record_audit_event(
        db,
        organization_id=organization_id,
        actor_user_id=current_user.id,
        action=AuditAction.DOCUMENT_DELETED,
        resource_type="document",
        resource_id=document_id,
    )
