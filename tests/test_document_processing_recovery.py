from datetime import datetime, timedelta, timezone

from sqlalchemy import update

import pytest

from backend.db.models import (
    Document,
    DocumentProcessingGeneration,
    DocumentStatus,
    User,
)
from backend.dependencies.database import get_session_factory
from backend.main import app, recover_stale_processing_jobs
from backend.repositories.document_repository import create_document
from backend.services.document_processing_recovery import (
    recover_stale_document_processing,
    recover_stale_processing_documents,
)
from backend.services.organization_service import create_organization_service


def create_processing_document(db, email):
    user = User(
        email=email,
        full_name=email.split("@")[0],
        password_hash="test-hash",
    )
    db.add(user)
    db.commit()
    db.refresh(user)

    organization = create_organization_service(
        db=db,
        name="Recovery Company",
        user_id=user.id,
    )

    document = create_document(
        db=db,
        organization_id=organization.id,
        uploaded_by=user.id,
        name="policy.pdf",
    )

    stale_at = (
        datetime.now(timezone.utc).replace(tzinfo=None)
        - timedelta(hours=1)
    )

    db.execute(
        update(Document)
        .where(Document.id == document.id)
        .values(
            status=DocumentStatus.PROCESSING,
            processing_attempt_id="stale-attempt-token",
            processing_lease_expires_at=stale_at,
            updated_at=stale_at,
        )
    )
    db.commit()
    db.refresh(document)
    return document


def test_stale_processing_document_is_recovered(db):
    document = create_processing_document(
        db,
        "recovery-single@example.com",
    )

    assert recover_stale_document_processing(
        db,
        document.id,
    ) is True

    db.expire_all()
    recovered = db.get(Document, document.id)

    assert recovered is not None
    assert recovered.status == DocumentStatus.PENDING
    assert recovered.failure_reason == (
        "Previous processing worker expired; document queued for retry"
    )
    assert recovered.processing_attempt_id is None
    assert recovered.processing_lease_expires_at is None


def test_fresh_processing_document_is_not_recovered(db):
    document = create_processing_document(
        db,
        "recovery-fresh@example.com",
    )
    db.execute(
        update(Document)
        .where(Document.id == document.id)
        .values(
            status=DocumentStatus.PROCESSING,
            processing_lease_expires_at=(
                datetime.now(timezone.utc).replace(tzinfo=None)
                + timedelta(minutes=30)
            ),
            updated_at=datetime.now(timezone.utc).replace(tzinfo=None),
        )
    )
    db.commit()

    assert recover_stale_document_processing(
        db,
        document.id,
    ) is False

    db.expire_all()
    fresh = db.get(Document, document.id)
    assert fresh is not None
    assert fresh.status == DocumentStatus.PROCESSING


def test_startup_recovery_handles_multiple_stale_documents(db):
    first = create_processing_document(
        db,
        "recovery-many-one@example.com",
    )
    second = create_processing_document(
        db,
        "recovery-many-two@example.com",
    )

    assert recover_stale_processing_documents(db) == 2

    db.expire_all()
    recovered_first = db.get(Document, first.id)
    recovered_second = db.get(Document, second.id)
    assert recovered_first.status == DocumentStatus.PENDING
    assert recovered_second.status == DocumentStatus.PENDING
    assert recovered_first.processing_attempt_id is None
    assert recovered_first.processing_lease_expires_at is None
    assert recovered_second.processing_attempt_id is None
    assert recovered_second.processing_lease_expires_at is None


def test_startup_recovery_resolves_overridden_session_factory(
    db,
    session_factory,
    monkeypatch,
):
    document = create_processing_document(
        db,
        "recovery-startup@example.com",
    )

    monkeypatch.setitem(
        app.dependency_overrides,
        get_session_factory,
        lambda: session_factory,
    )

    recover_stale_processing_jobs()

    db.expire_all()
    recovered = db.get(Document, document.id)

    assert recovered is not None
    assert recovered.status == DocumentStatus.PENDING


def test_document_processing_attempt_fields_round_trip(db):
    document = create_processing_document(
        db,
        "recovery-attempt-schema@example.com",
    )

    attempt_id = "12345678-1234-1234-1234-123456789abc"
    lease_expiry = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(minutes=30)

    db.execute(
        update(Document)
        .where(Document.id == document.id)
        .values(
            processing_attempt_id=attempt_id,
            processing_lease_expires_at=lease_expiry,
        )
    )
    db.commit()

    db.expire_all()
    persisted = db.get(Document, document.id)

    assert persisted is not None
    assert persisted.processing_attempt_id == attempt_id
    assert persisted.processing_lease_expires_at == lease_expiry

def _add_staging_generation(db, document, attempt_id, generation_id):
    generation = DocumentProcessingGeneration(
        id=generation_id,
        document_id=document.id,
        organization_id=document.organization_id,
        attempt_id=attempt_id,
        status="staging",
    )
    db.add(generation)
    db.commit()
    return generation


def test_single_recovery_abandons_only_stale_attempt_staging_generations(db):
    # An unrelated document with a NULL active pointer must not satisfy the
    # active-generation exclusion predicate for this document.
    create_processing_document(db, "recovery-active-pointer-unrelated@example.com")
    document = create_processing_document(
        db,
        "recovery-abandon-single@example.com",
    )
    _add_staging_generation(
        db, document, "stale-attempt-token", "stale-generation-id"
    )
    _add_staging_generation(
        db, document, "different-attempt-token", "unrelated-generation-id"
    )
    _add_staging_generation(
        db, document, "stale-attempt-token", "active-pointer-generation"
    )
    document.active_generation_id = "active-pointer-generation"
    db.commit()

    assert recover_stale_document_processing(db, document.id) is True
    db.expire_all()

    stale_generation = db.get(
        DocumentProcessingGeneration, "stale-generation-id"
    )
    unrelated_generation = db.get(
        DocumentProcessingGeneration, "unrelated-generation-id"
    )
    recovered = db.get(Document, document.id)
    assert recovered.status == DocumentStatus.PENDING
    assert recovered.processing_attempt_id is None
    active_pointer_generation = db.get(
        DocumentProcessingGeneration, "active-pointer-generation"
    )
    assert stale_generation.status == "abandoned"
    assert unrelated_generation.status == "staging"
    assert active_pointer_generation.status == "staging"
    assert recovered.active_generation_id == "active-pointer-generation"


def test_bulk_recovery_abandons_staging_generation_for_each_stale_attempt(db):
    first = create_processing_document(
        db, "recovery-abandon-bulk-one@example.com"
    )
    second = create_processing_document(
        db, "recovery-abandon-bulk-two@example.com"
    )
    _add_staging_generation(
        db, first, "stale-attempt-token", "bulk-stale-generation-one"
    )
    _add_staging_generation(
        db, second, "stale-attempt-token", "bulk-stale-generation-two"
    )

    assert recover_stale_processing_documents(db) == 2
    db.expire_all()

    assert db.get(
        DocumentProcessingGeneration, "bulk-stale-generation-one"
    ).status == "abandoned"
    assert db.get(
        DocumentProcessingGeneration, "bulk-stale-generation-two"
    ).status == "abandoned"


def test_expired_lease_is_recovered_even_with_recent_updated_at(db):
    document = create_processing_document(
        db,
        "recovery-expired-lease-recent-update@example.com",
    )
    db.execute(
        update(Document)
        .where(Document.id == document.id)
        .values(
            processing_lease_expires_at=(
                datetime.now(timezone.utc).replace(tzinfo=None)
                - timedelta(seconds=1)
            ),
            updated_at=datetime.now(timezone.utc).replace(tzinfo=None),
        )
    )
    db.commit()

    assert recover_stale_document_processing(db, document.id) is True
    db.expire_all()
    assert db.get(Document, document.id).status == DocumentStatus.PENDING


def test_unexpired_lease_is_not_recovered_when_updated_at_is_old(db):
    document = create_processing_document(
        db,
        "recovery-live-lease-old-update@example.com",
    )
    db.execute(
        update(Document)
        .where(Document.id == document.id)
        .values(
            processing_lease_expires_at=(
                datetime.now(timezone.utc).replace(tzinfo=None)
                + timedelta(minutes=10)
            ),
            updated_at=(
                datetime.now(timezone.utc).replace(tzinfo=None)
                - timedelta(hours=1)
            ),
        )
    )
    db.commit()

    assert recover_stale_document_processing(db, document.id) is False
    db.expire_all()
    assert db.get(Document, document.id).status == DocumentStatus.PROCESSING


def test_lease_less_legacy_processing_is_not_recovered_by_timestamp(db):
    document = create_processing_document(
        db,
        "recovery-lease-less-legacy@example.com",
    )
    stale_at = (
        datetime.now(timezone.utc).replace(tzinfo=None)
        - timedelta(hours=1)
    )
    db.execute(
        update(Document)
        .where(Document.id == document.id)
        .values(
            processing_attempt_id=None,
            processing_lease_expires_at=None,
            updated_at=stale_at,
        )
    )
    db.commit()

    assert recover_stale_document_processing(db, document.id) is False
    assert recover_stale_processing_documents(db) == 0

    db.expire_all()
    unchanged = db.get(Document, document.id)
    assert unchanged.status == DocumentStatus.PROCESSING
    assert unchanged.processing_attempt_id is None
    assert unchanged.processing_lease_expires_at is None


def test_missing_lease_with_attempt_token_is_not_recovered_by_timestamp(db):
    document = create_processing_document(
        db,
        "recovery-missing-lease-attempt@example.com",
    )
    db.execute(
        update(Document)
        .where(Document.id == document.id)
        .values(
            processing_attempt_id="malformed-attempt-without-lease",
            processing_lease_expires_at=None,
            updated_at=(
                datetime.now(timezone.utc).replace(tzinfo=None)
                - timedelta(hours=1)
            ),
        )
    )
    db.commit()

    assert recover_stale_document_processing(db, document.id) is False
    db.expire_all()
    unchanged = db.get(Document, document.id)
    assert unchanged.status == DocumentStatus.PROCESSING
    assert unchanged.processing_attempt_id == "malformed-attempt-without-lease"



def test_dispatcher_requeues_and_dispatches_expired_document(
    db,
    session_factory,
    monkeypatch,
):
    from backend.services import document_processing_dispatcher

    document = create_processing_document(
        db,
        "recovery-dispatch@example.com",
    )
    db.execute(
        update(Document)
        .where(Document.id == document.id)
        .values(
            storage_key="org/1/documents/policy.pdf",
            processing_lease_expires_at=(
                datetime.now(timezone.utc).replace(tzinfo=None)
                - timedelta(minutes=5)
            ),
        )
    )
    db.commit()

    monkeypatch.setitem(
        app.dependency_overrides,
        get_session_factory,
        lambda: session_factory,
    )
    dispatched = []
    monkeypatch.setattr(
        document_processing_dispatcher,
        "process_document_background",
        lambda document_id, _factory: dispatched.append(document_id),
    )

    dispatched_id = document_processing_dispatcher.dispatch_next_pending_document(
        app
    )

    assert dispatched_id == document.id
    assert dispatched == [document.id]
    db.expire_all()
    recovered = db.get(Document, document.id)
    assert recovered.status == DocumentStatus.PENDING
    assert recovered.processing_attempt_id is None
    assert recovered.processing_lease_expires_at is None


def test_dispatcher_skips_metadata_only_pending_documents(
    db,
    session_factory,
    monkeypatch,
):
    from backend.services import document_processing_dispatcher

    user = User(
        email="recovery-metadata-only@example.com",
        full_name="Recovery Metadata Only",
        password_hash="test-hash",
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    organization = create_organization_service(
        db=db,
        name="Metadata Only Company",
        user_id=user.id,
    )
    create_document(
        db=db,
        organization_id=organization.id,
        uploaded_by=user.id,
        name="metadata-only.pdf",
    )
    monkeypatch.setitem(
        app.dependency_overrides,
        get_session_factory,
        lambda: session_factory,
    )
    dispatched = []
    monkeypatch.setattr(
        document_processing_dispatcher,
        "process_document_background",
        lambda document_id, _factory: dispatched.append(document_id),
    )

    assert document_processing_dispatcher.dispatch_next_pending_document(app) is None
    assert dispatched == []


def test_background_worker_defers_when_local_processing_slot_is_busy():
    from backend.services import document_processing_worker

    semaphore = document_processing_worker._PROCESSING_SEMAPHORE
    assert semaphore.acquire(blocking=False)
    try:
        document_processing_worker.process_document_background(
            987654,
            lambda: pytest.fail("worker must not open a session while busy"),
        )
    finally:
        semaphore.release()
