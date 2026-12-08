from uuid import uuid4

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


def test_real_qdrant_generation_upsert_search_and_scoped_delete(
    real_qdrant,
):
    organization_id = 911
    document_id = 9110
    other_document_id = 9111
    generation_id = str(uuid4())
    other_generation_id = str(uuid4())
    vector = [1.0] + [0.0] * (settings.embedding_dimension - 1)

    real_qdrant.upsert_generation_chunks(
        [
            (generation_id, vector, organization_id, document_id, 0, 1),
            (other_generation_id, vector, organization_id, other_document_id, 0, 1),
        ]
    )

    try:
        assert real_qdrant.count_generation_chunks(
            generation_id, document_id, organization_id
        ) == 1
        assert real_qdrant.count_generation_chunks(
            other_generation_id, other_document_id, organization_id
        ) == 1

        active_scope = real_qdrant.search_generation(
            query_vector=vector,
            organization_id=organization_id,
            generation_ids=[generation_id],
            limit=5,
        )
        assert [point.payload["generation_id"] for point in active_scope.points] == [
            generation_id
        ]

        wrong_tenant = real_qdrant.search_generation(
            query_vector=vector,
            organization_id=organization_id + 1,
            generation_ids=[generation_id],
            limit=5,
        )
        assert wrong_tenant.points == []

        real_qdrant.delete_generation_chunks(
            generation_id, document_id, organization_id
        )

        assert real_qdrant.count_generation_chunks(
            generation_id, document_id, organization_id
        ) == 0
        assert real_qdrant.count_generation_chunks(
            other_generation_id, other_document_id, organization_id
        ) == 1
    finally:
        real_qdrant.delete_generation_chunks(
            generation_id, document_id, organization_id
        )
        real_qdrant.delete_generation_chunks(
            other_generation_id, other_document_id, organization_id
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
