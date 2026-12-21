import re
import time
from dataclasses import dataclass
from typing import Callable, Iterator

from sqlalchemy.orm import Session

from backend.core.exceptions import LLMGenerationError
from backend.repositories.qdrant_repository import QdrantRepository
from backend.services.embedding_service import EmbeddingService
from backend.services.generation_service import (
    NO_CONTEXT_ANSWER,
    StreamedCitationFilter,
    finalize_streamed_answer,
    generate_answer,
    stream_answer,
    usable_chunks,
)
from backend.services.hybrid_retrieval_service import hybrid_retrieve_chunks
from backend.repositories.document_generation_repository import get_legacy_document_ids
from backend.services.llm.base import LLMClient, LLMUsage
from backend.services.retrieval_service import RetrievedChunk
from backend.services.query_normalization_service import normalize_query_for_tenant
from backend.services.knowledge_base_overview_service import (
    get_knowledge_base_overview_evidence,
    get_knowledge_base_overview_page,
    is_document_inventory_question,
    is_knowledge_base_overview_question,
)


_MULTI_PART_CLAUSE = re.compile(
    r"(?:,\s*(?:and\s+)?|\s+and\s+)(?=(?:what|how|why|who|which|when|where|"
    r"compare|explain|identify|list|summari[sz]e|describe|calculate)\b)",
    re.IGNORECASE,
)


def split_multi_question(question: str, *, max_parts: int = 4) -> list[str]:
    """Conservatively split explicit question clauses, never arbitrary prose."""
    normalized = question.strip()
    if not normalized:
        return []
    if max_parts < 2:
        raise ValueError("max_parts must be at least two")
    starters = (
        r"what|how|why|who|which|when|where|can|could|does|do|is|are|"
        r"will|would|compare|explain|identify|list|summari[sz]e|describe|calculate"
    )
    separator = (
        rf"[?.!;]\s*(?=(?:{starters})\b)"
        rf"|,\s*(?:and\s+)?(?=(?:{starters})\b)"
        rf"|\s+and\s+(?=(?:{starters})\b)"
    )
    parts = re.split(separator, normalized, flags=re.IGNORECASE)
    parts = [
        re.sub(r"^and\s+", "", part.strip(" ,;"), flags=re.IGNORECASE)
        for part in parts if part.strip(" ,;")
    ]
    if len(parts) <= 1:
        return [normalized]
    if len(parts) > max_parts:
        parts = [*parts[:max_parts - 1], "; ".join(parts[max_parts - 1:])]
    return parts


def _retrieve_question_parts(
    *, db, organization_id, question, embedding_service,
    qdrant_repository, retrieval_limit, document_ids, retrieve_fn,
):
    parts = split_multi_question(question)
    merged = {}
    part_hits = {index: set() for index in range(len(parts))}
    for index, part in enumerate(parts):
        retrieval_question = (
            part if index == 0 else f"{parts[0]} {part}"
        )
        if retrieve_fn is None and db is not None:
            retrieval_question = normalize_query_for_tenant(
                db=db,
                organization_id=organization_id,
                query=retrieval_question,
                document_ids=document_ids,
            )
        retrieved = _retrieve_chunks(
            db=db, organization_id=organization_id, query=retrieval_question,
            embedding_service=embedding_service,
            qdrant_repository=qdrant_repository, limit=retrieval_limit,
            document_ids=document_ids, retrieve_fn=retrieve_fn,
        )
        for chunk in retrieved:
            identity = (
                chunk.organization_id,
                chunk.document_id,
                chunk.chunk_id,
                chunk.generation_id,
            )
            part_hits[index].add(identity)
            current = merged.get(identity)
            if current is None or chunk.score > current.score:
                merged[identity] = chunk
    chunks = sorted(
        merged.values(), key=lambda chunk: chunk.score, reverse=True
    )[:min(20, retrieval_limit * len(parts))]
    citation_indexes = {
        (
            chunk.organization_id,
            chunk.document_id,
            chunk.chunk_id,
            chunk.generation_id,
        ): index
        for index, chunk in enumerate(usable_chunks(chunks), start=1)
    }
    evidence_by_part = [
        sorted(
            citation_indexes[identity]
            for identity in part_hits[index]
            if identity in citation_indexes
        )
        for index in range(len(parts))
    ]
    return parts, chunks, evidence_by_part


def _multi_question_generation_prompt(
    question: str,
    parts: list[str],
    evidence_by_part: list[list[int]],
) -> str:
    if len(parts) <= 1:
        return question
    instructions = [
        "Answer each distinct request separately. Use only its associated "
        "evidence passage numbers below; cite each factual claim. If a part "
        "has no supporting passage, identify it as unsupported and do not guess."
    ]
    for index, part in enumerate(parts):
        citations = ", ".join(
            f"[{number}]" for number in evidence_by_part[index]
        ) or "none"
        instructions.append(
            f"{index + 1}. {part} — retrieved evidence: {citations}"
        )
    return question + "\n\n" + "\n".join(instructions)

def _retrieve_chunks(
    *,
    db: Session,
    organization_id: int,
    query: str,
    embedding_service: EmbeddingService,
    qdrant_repository: QdrantRepository,
    limit: int,
    document_ids: list[int] | None,
    retrieve_fn: Callable | None,
) -> list[RetrievedChunk]:
    # Production RAG must use the generation-based pipeline. Custom injected
    # retrieval functions retain their existing signature for tests/extensions.
    if retrieve_fn is None:
        chunks = hybrid_retrieve_chunks(
            db=db,
            organization_id=organization_id,
            query=query,
            embedding_service=embedding_service,
            qdrant_repository=qdrant_repository,
            limit=limit,
            document_ids=document_ids,
            use_active_generations=True,
        )
        # Retrieve legacy documents independently even when active-generation
        # retrieval has hits. Mixed tenants must not silently lose older files.
        legacy_document_ids = get_legacy_document_ids(
            db=db,
            organization_id=organization_id,
            document_ids=document_ids,
        )
        if not legacy_document_ids:
            return chunks
        legacy_chunks = hybrid_retrieve_chunks(
            db=db,
            organization_id=organization_id,
            query=query,
            embedding_service=embedding_service,
            qdrant_repository=qdrant_repository,
            limit=limit,
            document_ids=legacy_document_ids,
            use_active_generations=False,
        )
        merged = {}
        for chunk in [*chunks, *legacy_chunks]:
            identity = (chunk.organization_id, chunk.document_id, chunk.chunk_id, chunk.generation_id)
            current = merged.get(identity)
            if current is None or chunk.score > current.score:
                merged[identity] = chunk
        return sorted(merged.values(), key=lambda chunk: chunk.score, reverse=True)[:limit]
    return retrieve_fn(
        db=db,
        organization_id=organization_id,
        query=query,
        embedding_service=embedding_service,
        qdrant_repository=qdrant_repository,
        limit=limit,
        document_ids=document_ids,
    )




@dataclass(frozen=True)
class RAGTiming:
    retrieval_ms: float
    generation_ms: float
    ttft_ms: float | None
    total_ms: float


@dataclass(frozen=True)
class RAGResponse:
    answer: str
    sources: list[RetrievedChunk]
    timing: RAGTiming
    usage: LLMUsage | None






def _static_stream_events(
    *,
    answer: str,
    retrieval_ms: float,
    total_ms: float,
) -> Iterator[dict]:
    yield {"type": "token", "delta": answer}
    yield {
        "type": "done",
        "answer": answer,
        "sources": [],
        "timing": {
            "retrieval_ms": retrieval_ms,
            "generation_ms": 0.0,
            "ttft_ms": total_ms,
            "total_ms": total_ms,
        },
        "usage": None,
    }

def _overview_inventory_answer(
    db: Session,
    organization_id: int,
    document_ids: list[int] | None,
) -> str:
    page = get_knowledge_base_overview_page(
        db,
        organization_id=organization_id,
        offset=0,
        limit=50,
        document_ids=document_ids,
    )
    if page["total_documents"] == 0:
        return "Your knowledge base does not contain any uploaded documents yet."
    lines = [
        f"Your knowledge base contains {page['total_documents']} document(s):"
    ]
    for item in page["documents"]:
        lines.append(f"- {item['name']} — {item['status']}")
    remaining = page["total_documents"] - len(page["documents"])
    if remaining > 0:
        lines.append(
            f"- {remaining} more document(s). Use the paginated knowledge-base overview endpoint to view the remaining documents."
        )
    return "\\n".join(lines)


def _overview_generation_question(question: str, metadata: dict) -> str:
    topics = ", ".join(metadata["top_topics"]) or "No topic metadata is available."
    return (
        "Answer the user's corpus-level question using the supplied document "
        "summaries as evidence. The summaries are extractive and belong to "
        "active document generations. Do not infer topics or facts not present "
        "in the summaries. Cite every document-specific claim.\n"
        f"Corpus document count: {metadata['total_documents']}\n"
        f"Ready documents: {metadata['ready_documents']}\n"
        f"Documents matching the topic request: {metadata['matched_documents']}\n"
        f"Document summaries included in this bounded context: {metadata['included_documents']}\n"
        f"Most frequent extracted topic terms: {topics}\n"
        f"User question: {question}"
    )

def answer_question(*, db: Session, organization_id: int, question: str, embedding_service: EmbeddingService, qdrant_repository: QdrantRepository, llm_client: LLMClient, retrieval_limit: int = 5, document_ids: list[int] | None = None, retrieve_fn: Callable | None = None, before_generation: Callable[[], None] | None = None) -> RAGResponse:
    if not question.strip():
        raise ValueError("Question cannot be empty")

    start = time.perf_counter()
    original_question = question.strip()
    if db is not None and retrieve_fn is None and is_knowledge_base_overview_question(original_question):
        retrieval_start = time.perf_counter()
        if is_document_inventory_question(original_question):
            answer = _overview_inventory_answer(db, organization_id, document_ids)
            retrieval_ms = (time.perf_counter() - retrieval_start) * 1000
            total_ms = (time.perf_counter() - start) * 1000
            return RAGResponse(
                answer=answer,
                sources=[],
                timing=RAGTiming(retrieval_ms, 0.0, None, total_ms),
                usage=None,
            )
        chunks, metadata = get_knowledge_base_overview_evidence(
            db,
            organization_id=organization_id,
            question=original_question,
            document_ids=document_ids,
        )
        retrieval_ms = (time.perf_counter() - retrieval_start) * 1000
        if not chunks:
            answer = (
                "Your knowledge base has no ready, extractable document summaries yet."
                if metadata["total_documents"] == 0
                else "I could not find sufficient active document-summary evidence for that knowledge-base question."
            )
            total_ms = (time.perf_counter() - start) * 1000
            return RAGResponse(
                answer=answer,
                sources=[],
                timing=RAGTiming(retrieval_ms, 0.0, None, total_ms),
                usage=None,
            )
        if before_generation is not None:
            before_generation()
        generation_start = time.perf_counter()
        generated = generate_answer(
            question=_overview_generation_question(original_question, metadata),
            chunks=chunks,
            llm_client=llm_client,
        )
        generation_ms = (time.perf_counter() - generation_start) * 1000
        total_ms = (time.perf_counter() - start) * 1000
        return RAGResponse(
            answer=generated.answer,
            sources=generated.sources,
            timing=RAGTiming(retrieval_ms, generation_ms, None, total_ms),
            usage=llm_client.last_usage,
        )

    retrieval_start = time.perf_counter()
    parts, chunks, evidence_by_part = _retrieve_question_parts(
        db=db, organization_id=organization_id, question=original_question,
        embedding_service=embedding_service, qdrant_repository=qdrant_repository,
        retrieval_limit=retrieval_limit, document_ids=document_ids,
        retrieve_fn=retrieve_fn,
    )
    retrieval_ms = (time.perf_counter() - retrieval_start) * 1000

    if usable_chunks(chunks) and before_generation is not None:
        before_generation()

    generation_start = time.perf_counter()
    generation_question = _multi_question_generation_prompt(
        original_question, parts, evidence_by_part
    )
    generated = generate_answer(question=generation_question, chunks=chunks, llm_client=llm_client)
    generation_ms = (time.perf_counter() - generation_start) * 1000
    total_ms = (time.perf_counter() - start) * 1000

    return RAGResponse(answer=generated.answer, sources=generated.sources, timing=RAGTiming(retrieval_ms=retrieval_ms, generation_ms=generation_ms, ttft_ms=None, total_ms=total_ms), usage=llm_client.last_usage)


def stream_answer_question(*, db: Session, organization_id: int, question: str, embedding_service: EmbeddingService, qdrant_repository: QdrantRepository, llm_client: LLMClient, retrieval_limit: int = 5, document_ids: list[int] | None = None, retrieve_fn: Callable | None = None, before_generation: Callable[[], None] | None = None) -> Iterator[dict]:
    if not question.strip():
        raise ValueError("Question cannot be empty")

    start = time.perf_counter()
    original_question = question.strip()
    if db is not None and retrieve_fn is None and is_knowledge_base_overview_question(original_question):
        retrieval_start = time.perf_counter()
        if is_document_inventory_question(original_question):
            answer = _overview_inventory_answer(db, organization_id, document_ids)
            retrieval_ms = (time.perf_counter() - retrieval_start) * 1000
            total_ms = (time.perf_counter() - start) * 1000
            return _static_stream_events(
                answer=answer,
                retrieval_ms=retrieval_ms,
                total_ms=total_ms,
            )
        chunks, metadata = get_knowledge_base_overview_evidence(
            db,
            organization_id=organization_id,
            question=original_question,
            document_ids=document_ids,
        )
        retrieval_ms = (time.perf_counter() - retrieval_start) * 1000
        if not chunks:
            answer = (
                "Your knowledge base has no ready, extractable document summaries yet."
                if metadata["total_documents"] == 0
                else "I could not find sufficient active document-summary evidence for that knowledge-base question."
            )
            total_ms = (time.perf_counter() - start) * 1000
            return _static_stream_events(
                answer=answer,
                retrieval_ms=retrieval_ms,
                total_ms=total_ms,
            )
        if before_generation is not None:
            before_generation()
        return _stream_events(
            question=_overview_generation_question(original_question, metadata),
            chunks=chunks,
            llm_client=llm_client,
            start=start,
            retrieval_ms=retrieval_ms,
        )

    retrieval_start = time.perf_counter()
    parts, chunks, evidence_by_part = _retrieve_question_parts(
        db=db, organization_id=organization_id, question=original_question,
        embedding_service=embedding_service, qdrant_repository=qdrant_repository,
        retrieval_limit=retrieval_limit, document_ids=document_ids,
        retrieve_fn=retrieve_fn,
    )
    retrieval_ms = (time.perf_counter() - retrieval_start) * 1000

    # Run quota checks before constructing StreamingResponse so a limit error
    # remains an ordinary HTTP response rather than an error inside an open SSE stream.
    if usable_chunks(chunks) and before_generation is not None:
        before_generation()

    return _stream_events(
        question=_multi_question_generation_prompt(
            original_question, parts, evidence_by_part
        ),
        chunks=chunks,
        llm_client=llm_client,
        start=start,
        retrieval_ms=retrieval_ms,
    )



def _stream_events(*, question: str, chunks: list[RetrievedChunk], llm_client: LLMClient, start: float, retrieval_ms: float) -> Iterator[dict]:
    ttft_ms: float | None = None
    chunks = usable_chunks(chunks)

    if not chunks:
        ttft_ms = (time.perf_counter() - start) * 1000
        yield {"type": "token", "delta": NO_CONTEXT_ANSWER}
        yield {"type": "done", "answer": NO_CONTEXT_ANSWER, "sources": [], "timing": {"retrieval_ms": retrieval_ms, "generation_ms": 0.0, "ttft_ms": ttft_ms, "total_ms": (time.perf_counter() - start) * 1000}, "usage": None}
        return

    collected: list[str] = []
    citation_filter = StreamedCitationFilter(len(chunks))
    generation_start = time.perf_counter()

    try:
        for delta in stream_answer(question=question, chunks=chunks, llm_client=llm_client):
            if not delta:
                continue
            if ttft_ms is None:
                ttft_ms = (time.perf_counter() - start) * 1000
            collected.append(delta)
            safe_delta = citation_filter.feed(delta)
            if safe_delta:
                yield {"type": "token", "delta": safe_delta}
    except LLMGenerationError:
        yield {"type": "error", "detail": "LLM provider request failed"}
        return

    remainder = citation_filter.flush()
    if remainder:
        yield {"type": "token", "delta": remainder}

    raw_answer = "".join(collected)
    if not raw_answer.strip():
        yield {"type": "error", "detail": "LLM provider request failed"}
        return

    answer = finalize_streamed_answer(raw_answer, chunks)
    generation_ms = (time.perf_counter() - generation_start) * 1000
    total_ms = (time.perf_counter() - start) * 1000

    yield {"type": "done", "answer": answer, "sources": list(chunks), "timing": {"retrieval_ms": retrieval_ms, "generation_ms": generation_ms, "ttft_ms": ttft_ms if ttft_ms is not None else total_ms, "total_ms": total_ms}, "usage": llm_client.last_usage}
