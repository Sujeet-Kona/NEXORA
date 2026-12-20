"""Tenant-scoped, paginated knowledge-base overview queries."""
from sqlalchemy import func
from sqlalchemy.orm import Session

from backend.db.models import Document, DocumentProcessingGeneration, DocumentStatus


def get_knowledge_base_overview_page(
    db: Session,
    *,
    organization_id: int,
    offset: int = 0,
    limit: int = 50,
) -> dict:
    """Return bounded document metadata for one authorized organization.

    The caller must enforce organization membership. Active-generation metadata
    is joined through the document's active pointer so staging, failed and
    retired generations can never leak into the overview.
    """
    if offset < 0 or not 1 <= limit <= 100:
        raise ValueError("Invalid overview pagination")

    counts = dict(
        db.query(Document.status, func.count(Document.id))
        .filter(Document.organization_id == organization_id)
        .group_by(Document.status)
        .all()
    )
    total = sum(counts.values())

    rows = (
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
        .order_by(Document.id.asc())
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
        "ready_documents": counts.get(DocumentStatus.READY, 0)
        + counts.get(DocumentStatus.READY.value, 0),
        "processing_documents": counts.get(DocumentStatus.PROCESSING, 0)
        + counts.get(DocumentStatus.PROCESSING.value, 0),
        "failed_documents": counts.get(DocumentStatus.FAILED, 0)
        + counts.get(DocumentStatus.FAILED.value, 0),
        "pending_documents": counts.get(DocumentStatus.PENDING, 0)
        + counts.get(DocumentStatus.PENDING.value, 0),
        "offset": offset,
        "limit": limit,
        "has_more": offset + len(documents) < total,
        "documents": documents,
    }
