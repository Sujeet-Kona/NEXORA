from types import SimpleNamespace
import pytest

from backend.core.config import settings
from backend.db.models import (
    DocumentGenerationChunk,
    DocumentProcessingGeneration,
    DocumentStatus,
)
from backend.repositories.document_generation_repository import (
    create_staging_generation,
    get_active_generation_chunks,
    promote_staging_generation,
    replace_staging_generation_chunks,
    list_abandoned_generation_cleanup_candidates,
)
from backend.repositories.document_repository import claim_document_processing_attempt
from backend.repositories.document_repository import create_document
from backend.services.document_generation_processing_service import (
    _abandon_and_delete_generation_vectors,
    process_document_generation,
)
from tests.document_processing_service_cases import (
    create_organization_service,
    create_user,
)


def _pending_document(db, email):
    user = create_user(db, email, "Generation Worker Test")
    organization = create_organization_service(
        db=db,
        name=f"Generation Worker Org {email}",
        user_id=user.id,
    )
    return create_document(
        db=db,
        organization_id=organization.id,
        uploaded_by=user.id,
        name="worker.pdf",
        storage_key="organizations/worker.pdf",
        content_type="application/pdf",
    )


class _VectorRepository:
    def __init__(
        self,
        fail_upsert=False,
        fail_after_accept=False,
        fail_delete=False,
    ):
        self.records = []
        self.fail_upsert = fail_upsert
        self.fail_after_accept = fail_after_accept
        self.fail_delete = fail_delete

    def upsert_generation_chunks(self, records):
        if self.fail_upsert:
            raise RuntimeError("Qdrant write failed")
        self.records.extend(records)
        if self.fail_after_accept:
            raise RuntimeError("Qdrant response was lost after accepting the write")

    def list_generation_chunk_indexes(self, **scope):
        return sorted(record[4] for record in self.records)

    def count_generation_chunks(self, generation_id, document_id, organization_id):
        return sum(
            record[0] == generation_id
            and record[2] == organization_id
            and record[3] == document_id
            for record in self.records
        )

    def delete_generation_chunks(self, generation_id, document_id, organization_id):
        if self.fail_delete:
            raise RuntimeError("Qdrant delete failed")
        self.records = [
            record
            for record in self.records
            if not (
                record[0] == generation_id
                and record[2] == organization_id
                and record[3] == document_id
            )
        ]


class _Embeddings:
    def embed_documents(self, texts):
        return [[0.1] * settings.embedding_dimension for _ in texts]


def _stub_extraction(monkeypatch):
    monkeypatch.setattr(
        "backend.services.document_generation_processing_service.LocalStorage.read",
        lambda self, key: b"fake bytes",
    )
    extracted = SimpleNamespace(
        text="extractable document text",
        page_count=1,
        word_count=3,
        character_count=len("extractable document text"),
    )
    spans = [
        SimpleNamespace(text="first chunk", page_start=1, page_end=1),
        SimpleNamespace(text="second chunk", page_start=1, page_end=1),
    ]
    monkeypatch.setattr(
        "backend.services.document_generation_processing_service.extract_document",
        lambda **kwargs: extracted,
    )
    monkeypatch.setattr(
        "backend.services.document_generation_processing_service.split_document",
        lambda document: spans,
    )


def test_attempt_owned_generation_processing_promotes_ready_document(
    db,
    monkeypatch,
):
    document = _pending_document(db, "generation-worker-success@example.com")
    _stub_extraction(monkeypatch)
    vectors = _VectorRepository()

    result = process_document_generation(
        db,
        document.id,
        _Embeddings(),
        vectors,
    )

    db.refresh(document)
    generation = (
        db.query(DocumentProcessingGeneration)
        .filter(DocumentProcessingGeneration.id == document.active_generation_id)
        .one()
    )
    assert result is True
    assert document.status == DocumentStatus.READY
    assert document.processing_attempt_id is None
    assert document.processing_lease_expires_at is None
    assert document.active_generation_id == generation.id
    assert generation.status == "active"
    assert len(vectors.records) == 2
    assert document.page_count == 1
    assert document.word_count == 3
    assert document.character_count == len("extractable document text")


def test_generation_processing_failure_preserves_no_active_generation(
    db,
    monkeypatch,
):
    document = _pending_document(db, "generation-worker-failure@example.com")
    _stub_extraction(monkeypatch)
    vectors = _VectorRepository(fail_upsert=True)

    result = process_document_generation(
        db,
        document.id,
        _Embeddings(),
        vectors,
    )

    db.refresh(document)
    failed_generation = (
        db.query(DocumentProcessingGeneration)
        .filter(
            DocumentProcessingGeneration.document_id == document.id,
        )
        .one()
    )
    assert result is False
    assert document.status == DocumentStatus.FAILED
    assert document.active_generation_id is None
    assert document.processing_attempt_id is None
    # The upsert raised, so Qdrant may have accepted it despite the client
    # error. Keep the generation eligible for reconciliation; do not assume
    # the failed request wrote nothing.
    assert failed_generation.status == "abandoned"
    assert vectors.records == []
    assert failed_generation.id in {
        candidate.id
        for candidate in list_abandoned_generation_cleanup_candidates(db)
    }


def test_qdrant_timeout_after_acceptance_is_not_compensated_optimistically(
    db, monkeypatch,
):
    document = _pending_document(db, "generation-worker-uncertain-write@example.com")
    _stub_extraction(monkeypatch)
    vectors = _VectorRepository(fail_after_accept=True)

    result = process_document_generation(
        db, document.id, _Embeddings(), vectors
    )

    generation = (
        db.query(DocumentProcessingGeneration)
        .filter(DocumentProcessingGeneration.document_id == document.id)
        .one()
    )
    assert result is False
    assert generation.status == "abandoned"
    assert len(vectors.records) == 2
    assert generation.id in {
        candidate.id
        for candidate in list_abandoned_generation_cleanup_candidates(db)
    }


def test_completed_qdrant_writes_are_cleaned_when_later_embedding_fails(
    db, monkeypatch,
):
    document = _pending_document(db, "generation-worker-safe-cleanup@example.com")
    _stub_extraction(monkeypatch)
    monkeypatch.setattr(settings, "embedding_batch_size", 1)
    vectors = _VectorRepository()

    class _FailSecondBatch:
        def __init__(self):
            self.calls = 0

        def embed_documents(self, texts):
            self.calls += 1
            if self.calls == 2:
                raise RuntimeError("embedding batch failed")
            return [[0.1] * settings.embedding_dimension for _ in texts]

    result = process_document_generation(
        db, document.id, _FailSecondBatch(), vectors
    )

    generation = (
        db.query(DocumentProcessingGeneration)
        .filter(DocumentProcessingGeneration.document_id == document.id)
        .one()
    )
    assert result is False
    assert generation.status == "failed"
    assert vectors.records == []
    assert (
        db.query(DocumentGenerationChunk)
        .filter(DocumentGenerationChunk.generation_id == generation.id)
        .count()
        == 0
    )


def test_failed_generation_with_delete_failure_remains_discoverable(
    db, monkeypatch,
):
    document = _pending_document(db, "generation-worker-cleanup-retry@example.com")
    _stub_extraction(monkeypatch)
    monkeypatch.setattr(settings, "embedding_batch_size", 1)
    vectors = _VectorRepository(fail_delete=True)

    class _FailSecondBatch:
        def __init__(self):
            self.calls = 0

        def embed_documents(self, texts):
            self.calls += 1
            if self.calls == 2:
                raise RuntimeError("embedding batch failed")
            return [[0.1] * settings.embedding_dimension for _ in texts]

    result = process_document_generation(
        db, document.id, _FailSecondBatch(), vectors
    )

    generation = (
        db.query(DocumentProcessingGeneration)
        .filter(DocumentProcessingGeneration.document_id == document.id)
        .one()
    )
    assert result is False
    assert generation.status == "failed"
    assert len(vectors.records) == 1
    assert generation.id in {
        candidate.id
        for candidate in list_abandoned_generation_cleanup_candidates(db)
    }


def test_late_qdrant_upsert_is_compensated_after_lease_loss(db, monkeypatch):
    document = _pending_document(db, "generation-worker-late-upsert@example.com")
    _stub_extraction(monkeypatch)
    vectors = _VectorRepository()
    renew_calls = 0

    def lose_ownership_while_upsert_is_in_flight(*args, **kwargs):
        nonlocal renew_calls
        renew_calls += 1
        # The fifth renewal is the post-upsert ownership check. Simulate a
        # competing recovery/claim while the synchronous Qdrant call is active.
        return renew_calls < 5

    monkeypatch.setattr(
        "backend.services.document_generation_processing_service._renew",
        lose_ownership_while_upsert_is_in_flight,
    )

    result = process_document_generation(
        db, document.id, _Embeddings(), vectors
    )

    generation = (
        db.query(DocumentProcessingGeneration)
        .filter(DocumentProcessingGeneration.document_id == document.id)
        .one()
    )
    assert result is False
    assert renew_calls == 5
    assert generation.status == "abandoned"
    assert document.active_generation_id is None
    assert vectors.records == []


def test_lease_loss_compensation_preserves_other_generation_and_tenant_vectors(
    db, monkeypatch,
):
    document = _pending_document(db, "generation-worker-scoped-cleanup@example.com")
    _stub_extraction(monkeypatch)
    vectors = _VectorRepository()
    sibling_records = [
        ("sibling-generation", [1.0], document.organization_id, document.id, 90, 1),
        ("other-tenant-generation", [1.0], document.organization_id + 1, document.id + 1, 91, 1),
    ]
    vectors.records.extend(sibling_records)
    renew_calls = 0

    def lose_ownership_after_upsert(*args, **kwargs):
        nonlocal renew_calls
        renew_calls += 1
        return renew_calls < 5

    monkeypatch.setattr(
        "backend.services.document_generation_processing_service._renew",
        lose_ownership_after_upsert,
    )

    result = process_document_generation(
        db, document.id, _Embeddings(), vectors
    )

    assert result is False
    assert vectors.records == sibling_records


def test_lease_loss_before_later_embedding_batch_cleans_prior_vectors(
    db, monkeypatch,
):
    document = _pending_document(db, "generation-worker-later-batch-loss@example.com")
    _stub_extraction(monkeypatch)
    monkeypatch.setattr(settings, "embedding_batch_size", 1)
    vectors = _VectorRepository()
    renew_calls = 0

    def lose_lease_before_second_embedding_batch(*args, **kwargs):
        nonlocal renew_calls
        renew_calls += 1
        return renew_calls < 6

    monkeypatch.setattr(
        "backend.services.document_generation_processing_service._renew",
        lose_lease_before_second_embedding_batch,
    )

    result = process_document_generation(
        db, document.id, _Embeddings(), vectors
    )

    generation = (
        db.query(DocumentProcessingGeneration)
        .filter(DocumentProcessingGeneration.document_id == document.id)
        .one()
    )
    assert result is False
    assert renew_calls == 6
    assert generation.status == "abandoned"
    assert vectors.records == []


def test_lease_loss_before_promotion_cleans_completed_generation_upserts(
    db, monkeypatch,
):
    document = _pending_document(db, "generation-worker-promotion-loss@example.com")
    _stub_extraction(monkeypatch)
    vectors = _VectorRepository()
    renew_calls = 0

    def lose_lease_before_promotion(*args, **kwargs):
        nonlocal renew_calls
        renew_calls += 1
        return renew_calls < 6

    monkeypatch.setattr(
        "backend.services.document_generation_processing_service._renew",
        lose_lease_before_promotion,
    )

    result = process_document_generation(
        db, document.id, _Embeddings(), vectors
    )

    generation = (
        db.query(DocumentProcessingGeneration)
        .filter(DocumentProcessingGeneration.document_id == document.id)
        .one()
    )
    assert result is False
    assert renew_calls == 6
    assert generation.status == "abandoned"
    assert vectors.records == []


def test_compensation_never_deletes_active_generation_vectors(db, monkeypatch):
    document = _pending_document(db, "generation-worker-active-cleanup@example.com")
    _stub_extraction(monkeypatch)
    vectors = _VectorRepository()

    result = process_document_generation(
        db, document.id, _Embeddings(), vectors
    )

    generation = (
        db.query(DocumentProcessingGeneration)
        .filter(DocumentProcessingGeneration.document_id == document.id)
        .one()
    )
    assert result is True
    assert generation.status == "active"
    assert document.active_generation_id == generation.id
    active_records = list(vectors.records)

    _abandon_and_delete_generation_vectors(
        db,
        generation.id,
        document.id,
        document.organization_id,
        generation.attempt_id,
        vectors,
    )

    assert vectors.records == active_records


def test_generation_processing_does_not_claim_ready_document(db):
    document = _pending_document(db, "generation-worker-not-claimable@example.com")
    document.status = DocumentStatus.READY
    db.commit()
    vectors = _VectorRepository()

    result = process_document_generation(
        db,
        document.id,
        _Embeddings(),
        vectors,
    )

    db.refresh(document)
    assert result is False
    assert document.status == DocumentStatus.READY
    assert vectors.records == []


def test_failed_replacement_keeps_previous_active_generation_retrievable(
    db,
    monkeypatch,
):
    document = _pending_document(
        db,
        "generation-worker-replacement-failure@example.com",
    )
    previous_attempt = claim_document_processing_attempt(db, document.id)
    assert previous_attempt is not None
    previous_generation = create_staging_generation(
        db,
        document.id,
        document.organization_id,
        previous_attempt,
    )
    assert previous_generation is not None
    replace_staging_generation_chunks(
        db,
        previous_generation,
        document.id,
        document.organization_id,
        previous_attempt,
        [("previous active policy content", 1, 1)],
    )
    assert promote_staging_generation(
        db,
        previous_generation,
        document.id,
        document.organization_id,
        previous_attempt,
    )
    db.commit()

    document.storage_key = "organizations/replacement.pdf"
    document.version = 2
    document.status = DocumentStatus.PENDING
    db.commit()
    monkeypatch.setattr(
        "backend.services.document_generation_processing_service.LocalStorage.read",
        lambda self, key: (_ for _ in ()).throw(
            FileNotFoundError("Replacement file unavailable")
        ),
    )

    result = process_document_generation(
        db,
        document.id,
        _Embeddings(),
        _VectorRepository(),
    )

    db.refresh(document)
    active_chunks = get_active_generation_chunks(
        db,
        organization_id=document.organization_id,
        document_ids=[document.id],
    )
    assert result is False
    assert document.status == DocumentStatus.FAILED
    assert document.active_generation_id == previous_generation
    assert [(chunk.text, chunk.generation_id) for chunk in active_chunks] == [
        ("previous active policy content", previous_generation),
    ]


def test_generation_index_parity_failure_finalizes_owned_attempt(
    db,
    monkeypatch,
):
    document = _pending_document(
        db,
        "generation-worker-parity-failure@example.com",
    )
    _stub_extraction(monkeypatch)

    class MissingVectorIndex(_VectorRepository):
        def list_generation_chunk_indexes(self, **scope):
            return []

    vectors = MissingVectorIndex()
    result = process_document_generation(
        db,
        document.id,
        _Embeddings(),
        vectors,
    )

    db.refresh(document)
    generation = (
        db.query(DocumentProcessingGeneration)
        .filter(DocumentProcessingGeneration.document_id == document.id)
        .one()
    )
    assert result is False
    assert document.status == DocumentStatus.FAILED
    assert document.processing_attempt_id is None
    assert document.processing_lease_expires_at is None
    assert generation.status == "failed"
    # The upserts returned successfully, so a failed readiness check can
    # safely compensate the inactive candidate instead of retaining vectors.
    assert vectors.records == []



def test_lease_loss_after_staging_abandons_inactive_generation(db, monkeypatch):
    document = _pending_document(db, "generation-worker-lease-loss@example.com")
    _stub_extraction(monkeypatch)
    vectors = _VectorRepository()
    renew_calls = 0


    def lose_lease_after_staging(*args, **kwargs):
        nonlocal renew_calls
        renew_calls += 1
        # First two renewals precede generation creation; third is before
        # embedding, after SQL staging has committed.
        return renew_calls < 3



    monkeypatch.setattr(
        "backend.services.document_generation_processing_service._renew",
        lose_lease_after_staging,
    )



    result = process_document_generation(
        db, document.id, _Embeddings(), vectors
    )


    generation = (
        db.query(DocumentProcessingGeneration)
        .filter(DocumentProcessingGeneration.document_id == document.id)
        .one()
    )
    assert result is False
    assert renew_calls == 3
    assert generation.status == "abandoned"
    assert document.active_generation_id is None
    assert vectors.records == []



def test_chunk_staging_ownership_loss_abandons_created_generation(
    db, monkeypatch,
):
    document = _pending_document(db, "generation-worker-stage-owner-loss@example.com")
    _stub_extraction(monkeypatch)
    monkeypatch.setattr(
        "backend.services.document_generation_processing_service.replace_staging_generation_chunks",
        lambda *args, **kwargs: None,
    )
    monkeypatch.setattr(
        "backend.services.document_generation_processing_service._owned",
        lambda *args, **kwargs: False,
    )

    result = process_document_generation(
        db, document.id, _Embeddings(), _VectorRepository()
    )

    generation = (
        db.query(DocumentProcessingGeneration)
        .filter(DocumentProcessingGeneration.document_id == document.id)
        .one()
    )
    assert result is False
    assert generation.status == "abandoned"
