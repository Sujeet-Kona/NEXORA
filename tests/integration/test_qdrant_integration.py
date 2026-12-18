import pytest

from backend.core.config import settings
from backend.repositories.qdrant_repository import (
    QdrantRepository,
)


@pytest.fixture
def real_qdrant():
    repository = QdrantRepository(
        is_local=False,
    )

    try:
        repository.client.get_collections()
    except Exception as exc:
        pytest.skip(
            f"Real Qdrant is not available: {exc}"
        )

    repository.ensure_collection()

    return repository


def test_real_qdrant_upsert_search_and_delete(
    real_qdrant,
):
    # Keep the infrastructure integration test independent of model downloads.
    vector = [1.0] + [0.0] * (settings.embedding_dimension - 1)

    chunk_id = 910001
    organization_id = 910
    document_id = 9100

    real_qdrant.upsert_chunks(
        [
            (
                chunk_id,
                vector,
                organization_id,
                document_id,
                0,
                    1,
            )
        ]
    )

    result = real_qdrant.search(
        query_vector=vector,
        organization_id=organization_id,
        limit=5,
    )

    assert any(
        point.id == chunk_id
        for point in result.points
    )

    try:
        wrong_tenant_result = real_qdrant.search(
            query_vector=vector,
            organization_id=organization_id + 1,
            limit=5,
        )

        assert all(
            point.id != chunk_id
            for point in wrong_tenant_result.points
        )

        document_filtered_result = real_qdrant.search(
            query_vector=vector,
            organization_id=organization_id,
            limit=5,
            document_ids=[document_id],
        )

        assert any(
            point.id == chunk_id
            for point in document_filtered_result.points
        )

        excluded_result = real_qdrant.search(
            query_vector=vector,
            organization_id=organization_id,
            limit=5,
            document_ids=[document_id + 1],
        )

        assert all(
            point.id != chunk_id
            for point in excluded_result.points
        )

        real_qdrant.delete_document_chunks(
            document_id=document_id,
            organization_id=organization_id + 1,
        )

        cross_tenant_result = real_qdrant.search(
            query_vector=vector,
            organization_id=organization_id,
            limit=5,
        )

        assert any(
            point.id == chunk_id
            for point in cross_tenant_result.points
        )
    finally:
        real_qdrant.delete_document_chunks(
            document_id=document_id,
            organization_id=organization_id,
        )

    deleted_result = real_qdrant.search(
        query_vector=vector,
        organization_id=organization_id,
        limit=5,
    )

    assert all(
        point.id != chunk_id
        for point in deleted_result.points
    )


def test_real_qdrant_collection_has_expected_dimension(
    real_qdrant,
):
    info = real_qdrant.client.get_collection(
        settings.qdrant_collection
    )

    vector_config = info.config.params.vectors

    if isinstance(vector_config, dict):
        size = next(
            iter(vector_config.values())
        ).size
    else:
        size = vector_config.size

    assert size == settings.embedding_dimension

def test_delayed_generation_upsert_is_cleaned_after_document_tombstone(
    postgres_db,
    real_qdrant,
    tmp_path,
    monkeypatch,
):
    """A delete tombstone waits for a pre-existing write intent to finish."""
    db = postgres_db
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from backend.db.models import (
        DocumentCleanupJob,
        DocumentStatus,
    )
    from backend.repositories.document_generation_repository import (
        create_staging_generation,
    )
    from backend.repositories.document_lifecycle_repository import (
        begin_generation_write_intent,
        finish_generation_write_intent,
        process_document_cleanup_job,
    )
    from backend.repositories.document_repository import (
        claim_document_processing_attempt,
        create_document,
    )
    from backend.services.document_service import delete_document_service
    from backend.services.organization_service import create_organization_service
    from backend.services.storage import LocalStorage
    from tests.document_processing_service_cases import create_user

    owner = create_user(
        db,
        "qdrant-delayed-delete-owner@example.com",
        "Qdrant Delayed Delete Owner",
    )
    organization = create_organization_service(
        db=db,
        name="Qdrant Delayed Delete Organization",
        user_id=owner.id,
    )
    document = create_document(
        db=db,
        organization_id=organization.id,
        uploaded_by=owner.id,
        name="delayed.pdf",
    )
    attempt_id = claim_document_processing_attempt(db, document.id)
    assert attempt_id is not None
    generation_id = create_staging_generation(
        db, document.id, organization.id, attempt_id
    )
    assert generation_id is not None
    db.commit()

    write_intent_id = begin_generation_write_intent(
        db,
        generation_id,
        document.id,
        organization.id,
        attempt_id,
        settings.qdrant_request_timeout_seconds,
        settings.qdrant_write_grace_seconds,
    )
    assert write_intent_id is not None

    # Model lease recovery while the original Qdrant request is still pending.
    document.status = DocumentStatus.PENDING
    document.processing_attempt_id = None
    document.processing_lease_expires_at = None
    db.commit()

    vector = [1.0] + [0.0] * (settings.embedding_dimension - 1)
    upsert_entered = Event()
    release_upsert = Event()
    original_upsert = real_qdrant.client.upsert

    def delayed_upsert(**kwargs):
        upsert_entered.set()
        if not release_upsert.wait(timeout=20):
            raise TimeoutError("test did not release delayed Qdrant upsert")
        return original_upsert(**kwargs)

    monkeypatch.setattr(real_qdrant.client, "upsert", delayed_upsert)

    with ThreadPoolExecutor(max_workers=1) as executor:
        pending_write = executor.submit(
            real_qdrant.upsert_generation_chunks,
            [(generation_id, vector, organization.id, document.id, 0, 1)],
        )
        try:
            assert upsert_entered.wait(timeout=10), (
                "generation upsert did not reach the controllable barrier"
            )

            # The service commits a durable tombstone and defers physical
            # cleanup because the write-intent row is still active.
            delete_document_service(
                db,
                organization.id,
                document.id,
                owner,
                real_qdrant,
            )
            cleanup_job = (
                db.query(DocumentCleanupJob)
                .filter(
                    DocumentCleanupJob.job_type == "document",
                    DocumentCleanupJob.document_id == document.id,
                    DocumentCleanupJob.organization_id == organization.id,
                )
                .one()
            )
            assert cleanup_job.status == "pending"
            assert real_qdrant.count_generation_chunks(
                generation_id, document.id, organization.id
            ) == 0

            release_upsert.set()
            pending_write.result(timeout=30)
            assert real_qdrant.count_generation_chunks(
                generation_id, document.id, organization.id
            ) == 1

            finish_generation_write_intent(
                db,
                write_intent_id,
                succeeded=True,
                uncertain_grace_seconds=settings.qdrant_write_grace_seconds,
            )
            assert process_document_cleanup_job(
                db,
                cleanup_job.id,
                real_qdrant,
                LocalStorage(str(tmp_path)),
            ) is True
            assert real_qdrant.count_generation_chunks(
                generation_id, document.id, organization.id
            ) == 0
        finally:
            release_upsert.set()
            try:
                pending_write.result(timeout=30)
            except Exception:
                pass
            monkeypatch.setattr(real_qdrant.client, "upsert", original_upsert)
            real_qdrant.delete_generation_chunks(
                generation_id, document.id, organization.id
            )

