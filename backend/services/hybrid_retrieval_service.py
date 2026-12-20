from dataclasses import dataclass, replace
import logging
import math
import time
from threading import Lock

from sentence_transformers import CrossEncoder
from sqlalchemy.orm import Session

from backend.core.config import settings
from backend.core.logging import LOGGER_NAME
from backend.core.exceptions import RerankingError
from backend.repositories.qdrant_repository import QdrantRepository
from backend.repositories.document_generation_repository import get_active_generation_chunks
from backend.services.embedding_service import EmbeddingService
from backend.services.retrieval_service import RetrievedChunk
from backend.services.retrievers import (
    ActiveGenerationDenseRetriever,
    ActiveGenerationLexicalRetriever,
    DenseRetriever,
    LexicalRetriever,
    Retriever,
)


logger = logging.getLogger(LOGGER_NAME)


@dataclass(frozen=True)
class HybridCandidate:
    chunk: RetrievedChunk
    rrf_score: float


def _sigmoid(logit: float) -> float:
    if logit >= 0:
        return 1.0 / (1.0 + math.exp(-logit))

    exponent = math.exp(logit)
    return exponent / (1.0 + exponent)


class Reranker:
    def __init__(
        self,
        model_name: str = "cross-encoder/ms-marco-MiniLM-L-6-v2",
    ):
        self.model = CrossEncoder(model_name)
        self._predict_lock = Lock()

    def rerank(
        self,
        query: str,
        chunks: list[RetrievedChunk],
    ) -> list[RetrievedChunk]:
        if not chunks:
            return []

        pairs = [
            [query, chunk.text]
            for chunk in chunks
        ]

        with self._predict_lock:
            scores = self.model.predict(pairs)

        if len(scores) != len(chunks):
            raise RuntimeError("Cross-encoder returned an invalid score count")

        ranked = sorted(
            zip(chunks, scores),
            key=lambda item: float(item[1]),
            reverse=True,
        )

        min_relevance = settings.retrieval_min_relevance
        grounded = []

        for chunk, logit in ranked:
            raw_logit = float(logit)
            if not math.isfinite(raw_logit):
                raise RuntimeError("Cross-encoder returned a non-finite score")
            relevance = _sigmoid(raw_logit)
            kept = relevance >= min_relevance

            # Cross-encoder logits are ranking scores, not calibrated
            # probabilities. The sigmoid is monotonic, but its output must
            # not be interpreted as a probability of relevance.
            logger.debug(
                (
                    "Cross-encoder candidate chunk_id=%d pages=%s-%s "
                    "raw_logit=%.6f sigmoid_score=%.6f "
                    "threshold=%.6f kept=%s"
                ),
                chunk.chunk_id,
                chunk.page_start,
                chunk.page_end,
                raw_logit,
                relevance,
                min_relevance,
                kept,
            )

            if kept:
                grounded.append(replace(chunk, score=relevance))

        if ranked and not grounded:
            logger.warning(
                "Cross-encoder filtered all %d candidates at min_relevance=%.6f",
                len(ranked),
                min_relevance,
            )

        return grounded


_reranker: Reranker | None = None
_reranker_lock = Lock()


def get_reranker() -> Reranker:
    global _reranker

    if _reranker is None:
        with _reranker_lock:
            if _reranker is None:
                _reranker = Reranker()

    return _reranker


def _rrf_fuse(
    rankings: list[list[RetrievedChunk]],
    k: int = 60,
) -> list[HybridCandidate]:
    if k <= 0:
        raise ValueError(
            "RRF constant k must be strictly positive"
        )

    scores: dict[tuple[int, int, int, str | None], float] = {}
    chunks: dict[tuple[int, int, int, str | None], RetrievedChunk] = {}

    for ranking in rankings:
        # Each retriever is weighted equally; we sum their rank scores.
        for rank, chunk in enumerate(ranking, start=1):
            identity = (
                chunk.organization_id,
                chunk.document_id,
                chunk.chunk_id,
                chunk.generation_id,
            )
            scores[identity] = (
                scores.get(identity, 0.0)
                + 1.0 / (k + rank)
            )
            chunks.setdefault(identity, chunk)

    ranked_ids = sorted(
        chunks,
        key=lambda identity: scores[identity],
        reverse=True,
    )

    return [
        HybridCandidate(
            chunk=chunks[chunk_id],
            rrf_score=scores[chunk_id],
        )
        for chunk_id in ranked_ids
    ]


def hybrid_retrieve_chunks(
    *,
    db: Session,
    organization_id: int,
    query: str,
    embedding_service: EmbeddingService,
    qdrant_repository: QdrantRepository,
    retrievers: list[Retriever] | None = None,
    dense_limit: int | None = None,
    lexical_limit: int | None = None,
    rerank_limit: int | None = None,
    final_limit: int | None = None,
    limit: int | None = None,
    document_ids: list[int] | None = None,
    use_active_generations: bool = False,
) -> list[RetrievedChunk]:
    if not query.strip():
        raise ValueError("Query cannot be empty")

    use_default_active_generation_retrievers = (
        retrievers is None and use_active_generations
    )
    if retrievers is None:
        if use_active_generations:
            retrievers = [
                ActiveGenerationDenseRetriever(
                    embedding_service,
                    qdrant_repository,
                    limit=dense_limit,
                ),
                ActiveGenerationLexicalRetriever(limit=lexical_limit),
            ]
        else:
            retrievers = [
                DenseRetriever(
                    embedding_service,
                    qdrant_repository,
                    limit=dense_limit,
                ),
                LexicalRetriever(limit=lexical_limit),
            ]
    elif dense_limit is not None or lexical_limit is not None:
        raise ValueError(
            "dense_limit and lexical_limit only apply to "
            "the default retrievers; configure limits on "
            "the passed retrievers instead"
        )

    if rerank_limit is None:
        rerank_limit = settings.retrieval_rerank_top_k

    if rerank_limit <= 0:
        raise ValueError(
            "rerank_limit must be greater than zero"
        )

    if limit is not None:
        if limit <= 0:
            raise ValueError("Limit must be greater than zero")
        final_limit = limit

    if final_limit is None:
        final_limit = settings.retrieval_top_k

    if final_limit <= 0:
        raise ValueError(
            "Final limit must be greater than zero"
        )

    # A rerank candidate pool smaller than the final answer pool means
    # the cross-encoder cannot improve ranking and would silently drop
    # results. Warn and widen the pool transparently.
    if rerank_limit < final_limit:
        logger.warning(
            "rerank_limit=%d < final_limit=%d; cross-encoder cannot "
            "improve diversity. Widening rerank pool automatically.",
            rerank_limit,
            final_limit,
        )
        rerank_limit = final_limit

    started_at = time.perf_counter()
    active_generation_chunks = None
    if use_default_active_generation_retrievers:
        # Both default active-generation retrievers must use the same SQL
        # snapshot. This avoids two full chunk reads and prevents dense and
        # lexical results from mixing generations during concurrent promotion.
        active_generation_chunks = get_active_generation_chunks(
            db=db,
            organization_id=organization_id,
            document_ids=document_ids,
        )

    rankings = []
    for retriever in retrievers:
        retrieve_kwargs = {
            "db": db,
            "organization_id": organization_id,
            "query": query,
            "document_ids": document_ids,
        }
        if (
            active_generation_chunks is not None
            and isinstance(
                retriever,
                (ActiveGenerationDenseRetriever, ActiveGenerationLexicalRetriever),
            )
        ):
            retrieve_kwargs["active_chunks"] = active_generation_chunks
        rankings.append(retriever.retrieve(**retrieve_kwargs))
    retriever_counts = [
        f"{type(retriever).__name__}:{len(ranking)}"
        for retriever, ranking in zip(retrievers, rankings)
    ]

    fused = _rrf_fuse(rankings)
    candidates = [
        candidate.chunk
        for candidate in fused[:rerank_limit]
    ]

    if not candidates:
        # Nothing to rerank; the cross-encoder has nothing meaningful to
        # do. Skip the (expensive) empty forward pass.
        logger.debug(
            "Hybrid retrieval empty retrievers=%s fused=%d elapsed_ms=%.2f",
            retriever_counts,
            len(fused),
            (time.perf_counter() - started_at) * 1000,
        )
        return []

    try:
        reranked = get_reranker().rerank(
            query=query,
            chunks=candidates,
        )
    except Exception as exc:
        logger.error(
            "Cross-encoder reranking failed",
            extra={"error_type": type(exc).__name__},
        )
        raise RerankingError(
            "Retrieval reranking temporarily unavailable"
        ) from exc
    results = reranked[:final_limit]

    # Never log the raw query, passage text, or tenant identifiers here.
    logger.debug(
        (
            "Hybrid retrieval complete retrievers=%s fused=%d "
            "rerank_candidates=%d retained=%d final=%d elapsed_ms=%.2f"
        ),
        retriever_counts,
        len(fused),
        len(candidates),
        len(reranked),
        len(results),
        (time.perf_counter() - started_at) * 1000,
    )

    return results
