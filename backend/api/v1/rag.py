import json
from typing import Iterable, Iterator

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from backend.core.config import settings
from backend.dependencies.database import get_db
from backend.dependencies.organization_authorization import CurrentOrganizationMember
from backend.services.providers import get_embedding_service, get_llm_client, get_qdrant_repository
from backend.repositories.qdrant_repository import QdrantRepository
from backend.schemas.rag import KnowledgeBaseOverviewResponse, RAGQueryRequest, RAGQueryResponse, RAGSourceResponse, RAGTimingResponse, RAGUsageResponse
from backend.services.embedding_service import EmbeddingService
from backend.services.llm.base import LLMClient
from backend.services.rag_service import answer_question, stream_answer_question
from backend.services.knowledge_base_overview_service import get_knowledge_base_overview_page
from backend.services.retrieval_service import RetrievedChunk
from backend.services.request_throttle import (
    enforce_rate_limit,
    openrouter_free_throttle,
    query_throttle,
)

router = APIRouter(prefix="/organizations", tags=["rag"])


@router.get(
    "/{organization_id}/knowledge-base/overview",
    response_model=KnowledgeBaseOverviewResponse,
)
def knowledge_base_overview(
    organization_id: int,
    _member: CurrentOrganizationMember,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=100),
    db: Session = Depends(get_db),
):
    enforce_rate_limit(query_throttle, f"{organization_id}:{_member.id}")
    return get_knowledge_base_overview_page(
        db,
        organization_id=organization_id,
        offset=offset,
        limit=limit,
    )


def _enforce_openrouter_free_quota() -> None:
    enforce_rate_limit(
        openrouter_free_throttle,
        "openrouter-free-account",
    )


def _build_sources(sources: Iterable[RetrievedChunk]) -> list[RAGSourceResponse]:
    return [RAGSourceResponse(citation_index=citation_index, chunk_id=source.chunk_id, document_id=source.document_id, document_name=source.document_name, chunk_index=source.chunk_index, score=source.score, page_start=source.page_start, page_end=source.page_end) for citation_index, source in enumerate(sources, start=1)]


def _build_timing(timing) -> RAGTimingResponse:
    return RAGTimingResponse(retrieval_ms=timing.retrieval_ms, generation_ms=timing.generation_ms, ttft_ms=timing.ttft_ms, total_ms=timing.total_ms)


def _build_usage(usage) -> RAGUsageResponse | None:
    if usage is None:
        return None

    input_tokens = getattr(usage, "input_tokens", None)
    output_tokens = getattr(usage, "output_tokens", None)
    total_tokens = getattr(usage, "total_tokens", None)

    values = (input_tokens, output_tokens, total_tokens)
    if any(
        value is not None
        and (isinstance(value, bool) or not isinstance(value, int))
        for value in values
    ):
        return None

    return RAGUsageResponse(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        total_tokens=total_tokens,
    )


@router.post("/{organization_id}/query", response_model=RAGQueryResponse)
def query_knowledge_base(organization_id: int, request: RAGQueryRequest, _member: CurrentOrganizationMember, db: Session = Depends(get_db), embedding_service: EmbeddingService = Depends(get_embedding_service), qdrant_repository: QdrantRepository = Depends(get_qdrant_repository), llm_client: LLMClient = Depends(get_llm_client)):
    enforce_rate_limit(query_throttle, f"{organization_id}:{_member.id}")
    before_generation = (
        _enforce_openrouter_free_quota
        if settings.llm_provider == "openai"
        and "openrouter.ai" in (settings.openai_base_url or "")
        else None
    )
    result = answer_question(db=db, organization_id=organization_id, question=request.question, embedding_service=embedding_service, qdrant_repository=qdrant_repository, llm_client=llm_client, retrieval_limit=settings.retrieval_top_k, document_ids=request.document_ids, before_generation=before_generation)
    return RAGQueryResponse(answer=result.answer, sources=_build_sources(result.sources), timing=_build_timing(result.timing), usage=_build_usage(result.usage))


def _sse_payload(event: dict) -> dict:
    event_type = event["type"]
    if event_type == "token":
        return {"delta": event["delta"]}
    if event_type == "error":
        return {"detail": event["detail"]}
    usage = event.get("usage")
    return {"answer": event["answer"], "sources":[source.model_dump() for source in _build_sources(event["sources"])], "timing":event["timing"], "usage": _build_usage(usage).model_dump() if usage is not None and _build_usage(usage) is not None else None}


def _sse_stream(events: Iterator[dict]) -> Iterator[str]:
    for event in events:
        yield "event: {}\ndata: {}\n\n".format(event["type"], json.dumps(_sse_payload(event)))


@router.post("/{organization_id}/query/stream")
def query_knowledge_base_stream(organization_id: int, request: RAGQueryRequest, _member: CurrentOrganizationMember, db: Session = Depends(get_db), embedding_service: EmbeddingService = Depends(get_embedding_service), qdrant_repository: QdrantRepository = Depends(get_qdrant_repository), llm_client: LLMClient = Depends(get_llm_client)):
    enforce_rate_limit(query_throttle, f"{organization_id}:{_member.id}")
    before_generation = (
        _enforce_openrouter_free_quota
        if settings.llm_provider == "openai"
        and "openrouter.ai" in (settings.openai_base_url or "")
        else None
    )
    events = stream_answer_question(db=db, organization_id=organization_id, question=request.question, embedding_service=embedding_service, qdrant_repository=qdrant_repository, llm_client=llm_client, retrieval_limit=settings.retrieval_top_k, document_ids=request.document_ids, before_generation=before_generation)
    return StreamingResponse(_sse_stream(events), media_type="text/event-stream", headers={"Cache-Control":"no-cache", "X-Accel-Buffering":"no"})
