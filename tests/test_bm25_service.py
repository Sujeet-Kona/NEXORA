from backend.services import bm25_service


class FakeChunk:
    def __init__(
        self,
        chunk_id,
        document_id,
        chunk_index,
        text,
        organization_id=2,
        page_start=None,
        page_end=None,
        generation_id=None,
    ):
        self.id = chunk_id
        self.document_id = document_id
        self.chunk_index = chunk_index
        self.text = text
        self.organization_id = organization_id
        self.page_start = page_start
        self.page_end = page_end
        self.generation_id = generation_id


def test_bm25_index_is_cached_and_invalidated(monkeypatch):
    chunks = [
        FakeChunk(
            1,
            10,
            0,
            "annual leave policy",
        ),
        FakeChunk(
            2,
            10,
            1,
            "password security policy",
        ),
    ]

    db = object()
    monkeypatch.setattr(
        bm25_service,
        "get_chunks_for_organization",
        lambda db, organization_id: chunks,
    )

    bm25_service._cache.clear()

    first = bm25_service.get_bm25_index(
        db=db,
        organization_id=2,
    )

    second = bm25_service.get_bm25_index(
        db=db,
        organization_id=2,
    )

    assert first is second

    bm25_service.invalidate_bm25_index(2)

    third = bm25_service.get_bm25_index(
        db=db,
        organization_id=2,
    )

    assert third is not first


def test_bm25_empty_corpus_returns_no_results(
    monkeypatch,
):
    empty_index = bm25_service.BM25Index([])

    assert empty_index.search(
        query="annual leave",
        limit=5,
    ) == []

    monkeypatch.setattr(
        bm25_service,
        "get_chunks_for_organization",
        lambda db, organization_id: [],
    )

    bm25_service._cache.clear()

    try:
        index = bm25_service.get_bm25_index(
            db=object(),
            organization_id=2,
        )

        assert index.search(
            query="annual leave",
            limit=5,
        ) == []

    finally:
        bm25_service._cache.clear()


def test_bm25_search_prefers_matching_chunk(monkeypatch):
    chunks = [
        FakeChunk(
            1,
            10,
            0,
            "annual leave policy provides vacation days",
        ),
        FakeChunk(
            2,
            10,
            1,
            "password security requires strong credentials",
        ),
    ]

    monkeypatch.setattr(
        bm25_service,
        "get_chunks_for_organization",
        lambda db, organization_id: chunks,
    )
    bm25_service._cache.clear()
    try:
        index = bm25_service.get_bm25_index(
            db=object(),
            organization_id=2,
        )
        results = index.search(query="annual leave", limit=1)
        assert len(results) == 1
        assert results[0][0].id == 1
    finally:
        bm25_service._cache.clear()


def test_bm25_search_filters_by_document_ids():
    chunks = [
        FakeChunk(
            1,
            10,
            0,
            "annual leave policy provides vacation days",
        ),
        FakeChunk(
            2,
            20,
            0,
            "annual leave rules for contractors",
        ),
    ]

    index = bm25_service.BM25Index(chunks)

    filtered = index.search(
        query="annual leave",
        limit=5,
        document_ids=[20],
    )

    assert [chunk.id for chunk, _ in filtered] == [2]

    missing = index.search(
        query="annual leave",
        limit=5,
        document_ids=[30],
    )

    assert missing == []

    unfiltered = index.search(
        query="annual leave",
        limit=5,
    )

    assert {
        chunk.id
        for chunk, _ in unfiltered
    } == {1, 2}


def test_bm25_document_filter_applies_before_limit():
    chunks = [
        FakeChunk(
            1,
            10,
            0,
            "annual leave policy vacation days",
        ),
        FakeChunk(
            2,
            10,
            1,
            "annual leave policy vacation days",
        ),
        FakeChunk(
            3,
            20,
            0,
            "annual leave policy",
        ),
    ]

    index = bm25_service.BM25Index(chunks)

    results = index.search(
        query="annual leave",
        limit=1,
        document_ids=[20],
    )

    assert len(results) == 1
    assert results[0][0].id == 3


def test_bm25_tokenizer_ignores_punctuation():
    chunk = FakeChunk(
        1,
        10,
        0,
        "Reimburse travel, meals, and lodging!",
    )

    index = bm25_service.BM25Index([chunk])

    assert index.search(
        query="meals",
        limit=1,
    )[0][0].id == 1

    assert index.search(
        query="travel,",
        limit=1,
    )[0][0].id == 1


def test_bm25_search_excludes_zero_score_chunks():
    chunks = [
        FakeChunk(
            1,
            10,
            0,
            "annual leave policy provides vacation days",
        ),
        FakeChunk(
            2,
            10,
            1,
            "password security requires strong credentials",
        ),
    ]

    index = bm25_service.BM25Index(chunks)

    results = index.search(
        query="annual leave",
        limit=5,
    )

    assert [chunk.id for chunk, _ in results] == [1]


def test_bm25_cached_chunks_survive_the_loading_session_closing(
    db,
    session_factory,
):
    from dataclasses import FrozenInstanceError

    import pytest

    from backend.db.models import (
        Document,
        DocumentChunk,
        DocumentStatus,
        Organization,
        User,
    )
    from backend.repositories.document_chunk_repository import (
        create_document_chunks,
    )

    user = User(
        email="bm25-detached-session@example.com",
        full_name="BM25 Session Test",
        password_hash="test-hash",
    )
    organization = Organization(name="BM25 Session Test")
    db.add_all([user, organization])
    db.flush()

    document = Document(
        organization_id=organization.id,
        uploaded_by=user.id,
        name="policy.pdf",
        status=DocumentStatus.READY,
    )
    db.add(document)
    db.flush()

    stored_chunks = create_document_chunks(
        db=db,
        document_id=document.id,
        organization_id=organization.id,
        chunks=[
            ("annual leave policy grants vacation days", 1, 2),
            ("password security requires strong credentials", 3, 3),
        ],
    )
    db.commit()

    organization_id = organization.id
    expected_chunk_id = stored_chunks[0].id
    bm25_service.invalidate_bm25_index(organization_id)

    first_session = session_factory()
    try:
        index = bm25_service.get_bm25_index(
            db=first_session,
            organization_id=organization_id,
        )
        assert index.chunks
        assert not isinstance(index.chunks[0], DocumentChunk)
        first_session.expire_all()
    finally:
        first_session.close()

    second_session = session_factory()
    try:
        cached_index = bm25_service.get_bm25_index(
            db=second_session,
            organization_id=organization_id,
        )
        results = cached_index.search(query="annual leave", limit=5)
    finally:
        second_session.close()
        bm25_service.invalidate_bm25_index(organization_id)

    assert cached_index is index
    assert results
    assert results[0][0].id == expected_chunk_id
    assert results[0][0].organization_id == organization_id
    assert results[0][0].page_start == 1
    assert results[0][0].page_end == 2

    with pytest.raises(FrozenInstanceError):
        results[0][0].text = "mutated cached content"



def test_active_generation_bm25_index_is_signature_cached_and_tenant_scoped():
    chunks = [
        FakeChunk(
            101,
            10,
            0,
            "annual leave policy",
            generation_id="generation-a",
        ),
        FakeChunk(
            102,
            10,
            1,
            "vacation allowance policy",
            generation_id="generation-a",
        ),
        FakeChunk(
            103,
            11,
            0,
            "private tenant content",
            organization_id=3,
            generation_id="foreign-generation",
        ),
    ]
    bm25_service._active_cache.clear()

    try:
        first = bm25_service.get_active_generation_bm25_index(2, chunks)
        second = bm25_service.get_active_generation_bm25_index(2, chunks)
        other_tenant = bm25_service.get_active_generation_bm25_index(3, chunks)

        assert first is second
        assert other_tenant is not first
        assert isinstance(first.chunks[0], bm25_service.BM25Chunk)
        assert first.chunks[0] is not chunks[0]
        assert first.chunks[0].generation_id == "generation-a"
        assert len(first.chunks) == 2
        assert all(chunk.organization_id == 2 for chunk in first.chunks)

        replaced = [
            FakeChunk(
                101,
                10,
                0,
                "annual leave policy",
                generation_id="generation-b",
            ),
            FakeChunk(
                102,
                10,
                1,
                "vacation allowance policy",
                generation_id="generation-b",
            ),
        ]
        replacement_index = bm25_service.get_active_generation_bm25_index(
            2,
            replaced,
        )
        assert replacement_index is not first

        bm25_service.invalidate_bm25_index(2)
        after_invalidation = bm25_service.get_active_generation_bm25_index(
            2,
            chunks,
        )
        assert after_invalidation is not first
        assert bm25_service.get_active_generation_bm25_index(
            3,
            chunks,
        ) is other_tenant
    finally:
        bm25_service._active_cache.clear()


def test_active_generation_bm25_index_does_not_cache_oversized_corpora(
    monkeypatch,
):
    monkeypatch.setattr(
        bm25_service,
        "_MAX_ACTIVE_INDEX_CHARACTERS",
        10,
    )
    chunks = [
        FakeChunk(
            201,
            20,
            0,
            "a corpus that exceeds the configured cache limit",
            generation_id="generation-large",
        )
    ]

    bm25_service._active_cache.clear()
    try:
        first = bm25_service.get_active_generation_bm25_index(2, chunks)
        second = bm25_service.get_active_generation_bm25_index(2, chunks)

        assert first is not second
    finally:
        bm25_service._active_cache.clear()
