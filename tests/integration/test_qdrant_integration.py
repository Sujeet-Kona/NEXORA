import pytest

from backend.core.config import settings
from backend.repositories.qdrant_repository import (
    QdrantRepository,
)
from backend.services.embedding_service import (
    EmbeddingService,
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
    embedding_service = EmbeddingService()

    text = "Employees receive 20 days of annual leave."

    vector = embedding_service.embed_documents(
        [text]
    )[0]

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


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Known lifecycle gap: a Qdrant upsert delayed before reaching the server "
        "can complete after a generation delete; durable external-write fencing "
        "and deletion tombstones are not implemented yet."
    ),
)
def test_delayed_generation_upsert_cannot_recreate_vectors_after_delete(
    real_qdrant,
    monkeypatch,
):
    """Regression contract for the accepted-but-delayed upsert/delete race.

    The barrier is immediately before the actual HTTP upsert. The delete
    completes first, then the already-issued worker request is released. Until
    a durable external-write fence/tombstone protocol is implemented, this
    test is expected to fail because the late upsert recreates the generation.
    """
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    generation_id = "a1a1a1a1-a1a1-41a1-81a1-a1a1a1a1a1a1"
    organization_id = 991
    document_id = 99101
    vector = [1.0] + [0.0] * (settings.embedding_dimension - 1)
    upsert_entered = Event()
    release_upsert = Event()
    original_upsert = real_qdrant.client.upsert

    def delayed_upsert(**kwargs):
        upsert_entered.set()
        if not release_upsert.wait(timeout=15):
            raise TimeoutError("test did not release delayed Qdrant upsert")
        return original_upsert(**kwargs)

    monkeypatch.setattr(real_qdrant.client, "upsert", delayed_upsert)

    with ThreadPoolExecutor(max_workers=1) as executor:
        pending_write = executor.submit(
            real_qdrant.upsert_generation_chunks,
            [(generation_id, vector, organization_id, document_id, 0, 1)],
        )
        try:
            assert upsert_entered.wait(timeout=10), (
                "generation upsert did not reach the controllable barrier"
            )

            # This delete is ordered and verified before the pending request is
            # allowed to reach Qdrant. Strong ordering cannot order a request
            # that has not reached the server yet.
            real_qdrant.delete_generation_chunks(
                generation_id=generation_id,
                document_id=document_id,
                organization_id=organization_id,
            )
            assert real_qdrant.count_generation_chunks(
                generation_id, document_id, organization_id
            ) == 0

            release_upsert.set()
            pending_write.result(timeout=20)

            # Required postcondition after the fencing/tombstone fix.
            assert real_qdrant.count_generation_chunks(
                generation_id, document_id, organization_id
            ) == 0
        finally:
            release_upsert.set()
            try:
                pending_write.result(timeout=20)
            except Exception:
                pass
            monkeypatch.setattr(real_qdrant.client, "upsert", original_upsert)
            real_qdrant.delete_generation_chunks(
                generation_id=generation_id,
                document_id=document_id,
                organization_id=organization_id,
            )
