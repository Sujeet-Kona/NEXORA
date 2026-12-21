from backend.db.models import (
    DocumentProcessingGeneration,
    DocumentStatus,
)
from backend.repositories.document_repository import create_document
from backend.services.knowledge_base_overview_service import (
    get_knowledge_base_overview_page,
)
from tests.document_processing_service_cases import (
    create_organization_service,
    create_user,
)


def _organization(db, email):
    user = create_user(db, email, "Overview Test")
    organization = create_organization_service(
        db=db,
        name=f"Overview Org {email}",
        user_id=user.id,
    )
    return user, organization


def test_overview_is_paginated_and_reads_only_active_generation_metadata(db):
    user, organization = _organization(db, "overview-page@example.com")
    documents = []
    for index in range(3):
        document = create_document(
            db=db,
            organization_id=organization.id,
            uploaded_by=user.id,
            name=f"document-{index}.pdf",
            storage_key=f"overview/{index}.pdf",
            content_type="application/pdf",
        )
        documents.append(document)

    for index, document in enumerate(documents):
        document.status = DocumentStatus.READY
        document.active_generation_id = f"generation-{index}"
        db.add(
            DocumentProcessingGeneration(
                id=f"generation-{index}",
                document_id=document.id,
                organization_id=organization.id,
                attempt_id=f"attempt-{index}",
                status="active",
                summary=f"Summary {index}",
                topics=["topic", str(index)],
            )
        )
    db.add(
        DocumentProcessingGeneration(
            id="stale-staging-generation",
            document_id=documents[0].id,
            organization_id=organization.id,
            attempt_id="stale-attempt",
            status="staging",
            summary="This stale summary must never be visible.",
            topics=["stale"],
        )
    )
    db.commit()

    first = get_knowledge_base_overview_page(
        db, organization_id=organization.id, offset=0, limit=2
    )
    second = get_knowledge_base_overview_page(
        db, organization_id=organization.id, offset=2, limit=2
    )

    assert first["total_documents"] == 3
    assert first["ready_documents"] == 3
    assert first["documents"][0]["summary"] == "Summary 0"
    assert "stale" not in first["documents"][0]["topics"]
    assert len(first["documents"]) == 2
    assert first["has_more"] is True
    assert second["has_more"] is False
    assert second["documents"][0]["summary"] == "Summary 2"


def test_overview_never_exposes_another_organizations_documents(db):
    user_a, organization_a = _organization(db, "overview-a@example.com")
    user_b, organization_b = _organization(db, "overview-b@example.com")
    create_document(
        db=db,
        organization_id=organization_a.id,
        uploaded_by=user_a.id,
        name="tenant-a.pdf",
        storage_key="overview/a.pdf",
        content_type="application/pdf",
    )
    create_document(
        db=db,
        organization_id=organization_b.id,
        uploaded_by=user_b.id,
        name="tenant-b.pdf",
        storage_key="overview/b.pdf",
        content_type="application/pdf",
    )
    db.commit()

    result = get_knowledge_base_overview_page(
        db, organization_id=organization_a.id
    )

    assert result["total_documents"] == 1
    assert [item["name"] for item in result["documents"]] == ["tenant-a.pdf"]


def test_overview_rejects_unbounded_or_invalid_pagination(db):
    import pytest

    with pytest.raises(ValueError, match="Invalid overview pagination"):
        get_knowledge_base_overview_page(
            db, organization_id=1, offset=-1, limit=50
        )
    with pytest.raises(ValueError, match="Invalid overview pagination"):
        get_knowledge_base_overview_page(
            db, organization_id=1, offset=0, limit=101
        )


def test_overview_intent_classifier_avoids_general_definition_questions():
    from backend.services.knowledge_base_overview_service import (
        is_document_inventory_question,
        is_knowledge_base_overview_question,
    )

    assert is_knowledge_base_overview_question(
        "What topics are covered in my knowledge base?"
    )
    assert is_knowledge_base_overview_question(
        "Which documents discuss machine learning?"
    )
    assert not is_knowledge_base_overview_question(
        "What is a knowledge base?"
    )
    assert not is_knowledge_base_overview_question(
        "What documents should I upload for RAG?"
    )
    assert is_knowledge_base_overview_question(
        "What information is available about machine learning?"
    )
    assert not is_document_inventory_question(
        "Which documents discuss machine learning?"
    )
    assert is_document_inventory_question(
        "What documents have I uploaded?"
    )


def test_overview_supports_legacy_documents_without_generation_metadata(db):
    from backend.db.models import DocumentChunk, DocumentStatus
    from backend.services.knowledge_base_overview_service import (
        get_knowledge_base_overview_evidence,
    )

    user, organization = _organization(db, "overview-legacy@example.com")
    document = create_document(
        db=db,
        organization_id=organization.id,
        uploaded_by=user.id,
        name="legacy-ml.pdf",
        storage_key="overview/legacy-ml.pdf",
        content_type="application/pdf",
    )
    document.status = DocumentStatus.READY
    db.add(DocumentChunk(
        document_id=document.id,
        organization_id=organization.id,
        chunk_index=0,
        page_start=1,
        page_end=1,
        text="Machine learning systems learn patterns from data.",
    ))
    db.commit()

    evidence, metadata = get_knowledge_base_overview_evidence(
        db,
        organization_id=organization.id,
        question="Which documents discuss machine learning?",
    )

    assert metadata["matched_documents"] == 1
    assert evidence[0].document_id == document.id
    assert evidence[0].document_name == "legacy-ml.pdf"
    assert "Machine learning" in evidence[0].text

    topic_evidence, topic_metadata = get_knowledge_base_overview_evidence(
        db,
        organization_id=organization.id,
        question="What information is available about machine learning?",
    )
    assert topic_metadata["topic_query"] is True
    assert [source.document_id for source in topic_evidence] == [document.id]


def test_overview_scans_multiple_pages_with_bounded_generation_context(db):
    from backend.db.models import (
        Document,
        DocumentGenerationChunk,
        DocumentProcessingGeneration,
        DocumentStatus,
    )
    from backend.services.knowledge_base_overview_service import (
        get_knowledge_base_overview_evidence,
    )

    user, organization = _organization(db, "overview-scale@example.com")
    for index in range(105):
        document = Document(
            organization_id=organization.id,
            uploaded_by=user.id,
            name=f"scale-{index:03d}.pdf",
            status=DocumentStatus.READY,
        )
        db.add(document)
        db.flush()
        generation_id = f"scale-generation-{index}"
        document.active_generation_id = generation_id
        db.add(DocumentProcessingGeneration(
            id=generation_id,
            document_id=document.id,
            organization_id=organization.id,
            attempt_id=f"scale-attempt-{index}",
            status="active",
            summary=f"Document {index} covers a unique subject.",
            topics=["shared-topic", f"subject-{index}"],
        ))
        # Persist the generation parent before inserting its composite-FK chunks.
        db.flush()
        db.add(DocumentGenerationChunk(
            generation_id=generation_id,
            document_id=document.id,
            organization_id=organization.id,
            chunk_index=0,
            page_start=1,
            page_end=1,
            text=f"Document {index} covers a unique subject.",
        ))
    db.commit()

    evidence, metadata = get_knowledge_base_overview_evidence(
        db,
        organization_id=organization.id,
        question="Summarise my knowledge base.",
    )

    assert metadata["total_documents"] == 105
    assert metadata["ready_documents"] == 105
    assert metadata["matched_documents"] == 105
    assert metadata["included_documents"] == 12
    assert len(evidence) == 12
    assert any(source.document_id > 12 for source in evidence)
    assert "shared-topic" in metadata["top_topics"]


def test_topic_discovery_searches_all_active_chunks_and_ignores_stale_legacy_chunks(db):
    from backend.db.models import (
        DocumentChunk,
        DocumentGenerationChunk,
    )
    from backend.services.knowledge_base_overview_service import (
        get_knowledge_base_overview_evidence,
    )

    user, organization = _organization(db, "overview-deep-topic@example.com")
    deep_document = create_document(
        db=db,
        organization_id=organization.id,
        uploaded_by=user.id,
        name="deep-topic.pdf",
        storage_key="overview/deep-topic.pdf",
        content_type="application/pdf",
    )
    stale_document = create_document(
        db=db,
        organization_id=organization.id,
        uploaded_by=user.id,
        name="stale-legacy.pdf",
        storage_key="overview/stale-legacy.pdf",
        content_type="application/pdf",
    )
    for document, generation_id in (
        (deep_document, "deep-topic-active-generation"),
        (stale_document, "stale-legacy-active-generation"),
    ):
        document.status = DocumentStatus.READY
        document.active_generation_id = generation_id
        db.add(DocumentProcessingGeneration(
            id=generation_id,
            document_id=document.id,
            organization_id=organization.id,
            attempt_id=(
                "attempt-deep-topic"
                if generation_id == "deep-topic-active-generation"
                else "attempt-stale-legacy"
            ),
            status="active",
            summary="The handbook explains organizational policies and operations.",
            topics=["handbook", "organizational", "policies"],
        ))
    # Generation chunks reference the composite generation ownership key.
    db.flush()
    db.add_all([
        DocumentGenerationChunk(
            generation_id="deep-topic-active-generation",
            document_id=deep_document.id,
            organization_id=organization.id,
            chunk_index=0,
            page_start=1,
            page_end=1,
            text="The handbook explains organizational policies and operations.",
        ),
        DocumentGenerationChunk(
            generation_id="deep-topic-active-generation",
            document_id=deep_document.id,
            organization_id=organization.id,
            chunk_index=1,
            page_start=2,
            page_end=2,
            text="Machine learning systems identify patterns in training data.",
        ),
        DocumentGenerationChunk(
            generation_id="stale-legacy-active-generation",
            document_id=stale_document.id,
            organization_id=organization.id,
            chunk_index=0,
            page_start=1,
            page_end=1,
            text="The policy defines employee benefits and leave.",
        ),
        DocumentChunk(
            document_id=stale_document.id,
            organization_id=organization.id,
            chunk_index=0,
            page_start=1,
            page_end=1,
            text="Machine learning legacy content must not be cited.",
        ),
    ])
    db.commit()

    evidence, metadata = get_knowledge_base_overview_evidence(
        db,
        organization_id=organization.id,
        question="What information is available about machine learning?",
    )

    assert metadata["matched_documents"] == 1
    assert [source.document_id for source in evidence] == [deep_document.id]
    assert evidence[0].chunk_index == 1
    assert "Machine learning systems" in evidence[0].text
