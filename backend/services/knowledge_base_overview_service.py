"""Tenant-scoped, paginated knowledge-base overview queries."""
import re
from collections import Counter

from sqlalchemy import func
from sqlalchemy.orm import Session

from backend.db.models import (
    Document,
    DocumentChunk,
    DocumentGenerationChunk,
    DocumentProcessingGeneration,
    DocumentStatus,
)
from backend.services.document_overview_service import build_document_overview


def get_knowledge_base_overview_page(
    db: Session,
    *,
    organization_id: int,
    offset: int = 0,
    limit: int = 50,
    document_ids: list[int] | None = None,
) -> dict:
    """Return bounded document metadata for one authorized organization.

    The caller must enforce organization membership. Active-generation metadata
    is joined through the document's active pointer so staging, failed and
    retired generations can never leak into the overview.
    """
    if offset < 0 or not 1 <= limit <= 100:
        raise ValueError("Invalid overview pagination")

    count_query = db.query(Document.status, func.count(Document.id)).filter(
        Document.organization_id == organization_id
    )
    if document_ids is not None:
        count_query = count_query.filter(Document.id.in_(document_ids))
    counts = dict(count_query.group_by(Document.status).all())
    total = sum(counts.values())

    rows_query = (
        db.query(
            Document.id,
            Document.name,
            Document.status,
            Document.page_count,
            Document.word_count,
            Document.character_count,
            DocumentProcessingGeneration.summary,
            DocumentProcessingGeneration.topics,
        )
        .outerjoin(
            DocumentProcessingGeneration,
            (DocumentProcessingGeneration.id == Document.active_generation_id)
            & (DocumentProcessingGeneration.document_id == Document.id)
            & (DocumentProcessingGeneration.organization_id == Document.organization_id)
            & (DocumentProcessingGeneration.status == "active"),
        )
        .filter(Document.organization_id == organization_id)
    )
    if document_ids is not None:
        rows_query = rows_query.filter(Document.id.in_(document_ids))
    rows = (
        rows_query.order_by(Document.id.asc())
        .offset(offset)
        .limit(limit)
        .all()
    )

    documents = [
        {
            "document_id": row.id,
            "name": row.name,
            "status": str(row.status),
            "page_count": row.page_count,
            "word_count": row.word_count,
            "character_count": row.character_count,
            "summary": row.summary,
            "topics": row.topics or [],
        }
        for row in rows
    ]
    return {
        "total_documents": total,
        "ready_documents": counts.get(DocumentStatus.READY, 0),
        "processing_documents": counts.get(DocumentStatus.PROCESSING, 0),
        "failed_documents": counts.get(DocumentStatus.FAILED, 0),
        "pending_documents": counts.get(DocumentStatus.PENDING, 0),
        "offset": offset,
        "limit": limit,
        "has_more": offset + len(documents) < total,
        "documents": documents,
    }


_OVERVIEW_STOPWORDS = frozenset(
    "about across all are available covered discuss document documents do does give have how "
    "important information in is main me my of on uploaded what which contains contain particular topic to".split()
)


def is_knowledge_base_overview_question(question: str) -> bool:
    """Recognize corpus/document inventory intent without catching normal facts."""
    normalized = re.sub(r"\s+", " ", question.lower()).strip()
    if re.search(
        r"\bwhat information (?:is )?(?:available|contained|included) "
        r"(?:in|about)\b",
        normalized,
    ):
        return True
    signals = (
        "my knowledge base",
        "our knowledge base",
        "uploaded knowledge base",
        "knowledge base overview",
        "knowledge base summary",
        "topics in the knowledge base",
        "my documents",
        "our documents",
        "uploaded documents",
        "documents i've uploaded",
        "documents i have uploaded",
        "which documents",
        "which document",
        "documents have i uploaded",
        "what documents are uploaded",
        "across all documents",
        "topics covered",
        "main subjects",
        "concepts covered",
        "overview of each document",
        "overview of each uploaded document",
    )
    return any(signal in normalized for signal in signals)


def get_knowledge_base_overview_evidence(
    db: Session,
    *,
    organization_id: int,
    question: str,
    document_ids: list[int] | None = None,
    max_documents: int = 12,
) -> tuple[list, dict]:
    """Aggregate active generation summaries in bounded SQL pages.

    Only a bounded set of document summaries is retained for generation. Topic
    frequencies are aggregated incrementally across pages, so the full corpus
    is never materialized in application memory.
    """
    from backend.services.retrieval_service import RetrievedChunk

    if not 1 <= max_documents <= 20:
        raise ValueError("max_documents must be between one and twenty")

    terms = [
        token for token in re.findall(r"[a-z][a-z0-9-]{1,}", question.lower())
        if token not in _OVERVIEW_STOPWORDS
    ]
    topic_query = len(terms) > 0 and any(
        phrase in question.lower()
        for phrase in ("which documents", "which document", "about", "discuss")
    )
    selected = []
    topic_counts = Counter()
    offset = 0
    page_size = 100
    total_documents = 0
    ready_documents = 0
    matching_documents = 0

    while True:
        page = get_knowledge_base_overview_page(
            db,
            organization_id=organization_id,
            offset=offset,
            limit=page_size,
            document_ids=document_ids,
        )
        total_documents = page["total_documents"]
        ready_documents = page["ready_documents"]
        if not page["documents"]:
            break
        page_ids = [item["document_id"] for item in page["documents"]]
        fallback_text = {}
        if page_ids:
            legacy_rows = (
                db.query(DocumentChunk.document_id, DocumentChunk.text)
                .join(
                    Document,
                    (Document.id == DocumentChunk.document_id)
                    & (Document.organization_id == DocumentChunk.organization_id),
                )
                .filter(
                    DocumentChunk.organization_id == organization_id,
                    DocumentChunk.document_id.in_(page_ids),
                    Document.active_generation_id.is_(None),
                    DocumentChunk.chunk_index == 0,
                )
                .all()
            )
            fallback_text.update(
                {row.document_id: row.text for row in legacy_rows}
            )
            active_rows = (
                db.query(
                    DocumentGenerationChunk.document_id,
                    DocumentGenerationChunk.text,
                )
                .join(
                    Document,
                    (Document.id == DocumentGenerationChunk.document_id)
                    & (Document.organization_id == DocumentGenerationChunk.organization_id)
                    & (Document.active_generation_id == DocumentGenerationChunk.generation_id),
                )
                .join(
                    DocumentProcessingGeneration,
                    (DocumentProcessingGeneration.id == DocumentGenerationChunk.generation_id)
                    & (DocumentProcessingGeneration.status == "active"),
                )
                .filter(
                    Document.organization_id == organization_id,
                    Document.id.in_(page_ids),
                    DocumentGenerationChunk.chunk_index == 0,
                )
                .all()
            )
            fallback_text.update(
                {row.document_id: row.text for row in active_rows}
            )
        topic_document_ids = None
        if topic_query and page_ids:
            active_topic_query = (
                db.query(DocumentGenerationChunk.document_id)
                .join(
                    Document,
                    (Document.id == DocumentGenerationChunk.document_id)
                    & (Document.organization_id == DocumentGenerationChunk.organization_id)
                    & (Document.active_generation_id == DocumentGenerationChunk.generation_id),
                )
                .join(
                    DocumentProcessingGeneration,
                    (DocumentProcessingGeneration.id == DocumentGenerationChunk.generation_id)
                    & (DocumentProcessingGeneration.status == "active"),
                )
                .filter(
                    Document.organization_id == organization_id,
                    Document.id.in_(page_ids),
                )
            )
            for term in terms:
                active_topic_query = active_topic_query.filter(
                    DocumentGenerationChunk.text.ilike(f"%{term}%")
                )
            legacy_topic_query = (
                db.query(DocumentChunk.document_id)
                .join(
                    Document,
                    (Document.id == DocumentChunk.document_id)
                    & (Document.organization_id == DocumentChunk.organization_id),
                )
                .filter(
                    DocumentChunk.organization_id == organization_id,
                    DocumentChunk.document_id.in_(page_ids),
                    Document.active_generation_id.is_(None),
                )
            )
            for term in terms:
                legacy_topic_query = legacy_topic_query.filter(
                    DocumentChunk.text.ilike(f"%{term}%")
                )
            topic_document_ids = {
                row.document_id for row in active_topic_query.distinct().all()
            } | {
                row.document_id for row in legacy_topic_query.distinct().all()
            }
        for item in page["documents"]:
            summary = item["summary"]
            topics = item["topics"]
            if not summary and item["document_id"] in fallback_text:
                summary, fallback_topics = build_document_overview(
                    fallback_text[item["document_id"]]
                )
                if not topics:
                    topics = fallback_topics
            if (
                item["status"] != DocumentStatus.READY.value
                and not summary
            ):
                continue
            topic_counts.update(topics)
            if len(topic_counts) > 10000:
                topic_counts = Counter(dict(topic_counts.most_common(5000)))
            if topic_query and item["document_id"] not in topic_document_ids:
                continue
            matching_documents += 1
            # Deterministic hash-priority sampling avoids bias toward the
            # earliest document IDs while keeping the generation context bounded.
            priority = (item["document_id"] * 2654435761) & 0xFFFFFFFF
            candidate = (
                priority,
                item["document_id"],
                {**item, "summary": summary, "topics": topics},
            )
            if len(selected) < max_documents:
                selected.append(candidate)
                selected.sort(key=lambda value: (value[0], value[1]))
            elif (priority, item["document_id"]) < (
                selected[-1][0], selected[-1][1]
            ):
                selected[-1] = candidate
                selected.sort(key=lambda value: (value[0], value[1]))
        offset += len(page["documents"])
        if not page["has_more"]:
            break

    selected = [item for _priority, _document_id, item in selected]
    selected_ids = [item["document_id"] for item in selected]
    chunk_rows = []
    if selected_ids:
        chunk_query = (
            db.query(
                DocumentGenerationChunk.id,
                DocumentGenerationChunk.document_id,
                DocumentGenerationChunk.organization_id,
                DocumentGenerationChunk.chunk_index,
                DocumentGenerationChunk.page_start,
                DocumentGenerationChunk.page_end,
                DocumentGenerationChunk.generation_id,
                DocumentGenerationChunk.text,
                Document.name,
            )
            .join(
                Document,
                (Document.id == DocumentGenerationChunk.document_id)
                & (Document.organization_id == DocumentGenerationChunk.organization_id)
                & (Document.active_generation_id == DocumentGenerationChunk.generation_id),
            )
            .join(
                DocumentProcessingGeneration,
                (DocumentProcessingGeneration.id == DocumentGenerationChunk.generation_id)
                & (DocumentProcessingGeneration.status == "active"),
            )
            .filter(
                Document.organization_id == organization_id,
                Document.id.in_(selected_ids),
            )
        )
        if topic_query:
            for term in terms:
                chunk_query = chunk_query.filter(
                    DocumentGenerationChunk.text.ilike(f"%{term}%")
                )
        else:
            chunk_query = chunk_query.filter(
                DocumentGenerationChunk.chunk_index == 0
            )
        chunk_rows = chunk_query.order_by(
            DocumentGenerationChunk.document_id.asc(),
            DocumentGenerationChunk.chunk_index.asc(),
        ).all()
    chunk_by_document = {}
    for row in chunk_rows:
        if topic_query:
            tokens = set(re.findall(r"[a-z][a-z0-9-]{1,}", row.text.lower()))
            if not all(term in tokens for term in terms):
                continue
        chunk_by_document.setdefault(row.document_id, row)
    missing_chunk_ids = [
        document_id for document_id in selected_ids
        if document_id not in chunk_by_document
    ]
    if missing_chunk_ids:
        legacy_query = (
            db.query(
                DocumentChunk.id,
                DocumentChunk.document_id,
                DocumentChunk.organization_id,
                DocumentChunk.chunk_index,
                DocumentChunk.page_start,
                DocumentChunk.page_end,
                DocumentChunk.text,
                Document.name,
            )
            .join(
                Document,
                (Document.id == DocumentChunk.document_id)
                & (Document.organization_id == DocumentChunk.organization_id),
            )
            .filter(
                Document.organization_id == organization_id,
                Document.id.in_(missing_chunk_ids),
                Document.active_generation_id.is_(None),
            )
        )
        if topic_query:
            for term in terms:
                legacy_query = legacy_query.filter(
                    DocumentChunk.text.ilike(f"%{term}%")
                )
        else:
            legacy_query = legacy_query.filter(DocumentChunk.chunk_index == 0)
        legacy_rows = legacy_query.order_by(
            DocumentChunk.document_id.asc(),
            DocumentChunk.chunk_index.asc(),
        ).all()
        for row in legacy_rows:
            if topic_query:
                tokens = set(re.findall(r"[a-z][a-z0-9-]{1,}", row.text.lower()))
                if not all(term in tokens for term in terms):
                    continue
            chunk_by_document.setdefault(row.document_id, row)

    evidence = []
    for item in selected:
        row = chunk_by_document.get(item["document_id"])
        if row is None:
            continue
        summary = item["summary"]
        if not summary:
            summary, _topics = build_document_overview(row.text)
        if not summary:
            summary = row.text[:1200]
        evidence.append(
            RetrievedChunk(
                chunk_id=row.id,
                document_id=row.document_id,
                organization_id=row.organization_id,
                chunk_index=row.chunk_index,
                text=row.text if topic_query else summary,
                score=1.0,
                page_start=row.page_start,
                page_end=row.page_end,
                document_name=row.name,
                generation_id=getattr(row, "generation_id", None),
            )
        )

    metadata = {
        "total_documents": total_documents,
        "ready_documents": ready_documents,
        "top_topics": [
            topic for topic, _count in topic_counts.most_common(20)
        ],
        "matched_documents": matching_documents,
        "included_documents": len(evidence),
        "topic_query": topic_query,
    }
    return evidence, metadata


def is_document_inventory_question(question: str) -> bool:
    normalized = re.sub(r"\s+", " ", question.lower()).strip()
    return any(
        signal in normalized
        for signal in (
            "what documents have i uploaded",
            "which documents have i uploaded",
            "what documents are uploaded",
            "documents have i uploaded",
            "documents i've uploaded",
            "list documents",
            "list my documents",
            "show my documents",
            "uploaded document names",
        )
    )
