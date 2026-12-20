"""Process-local BM25 lexical index.

The cache stores immutable value snapshots rather than SQLAlchemy ORM
instances. Cached retrieval results therefore remain usable after the
database session that loaded them has been closed or expired.

The index cache is process-local. Each worker maintains an independent
copy, and invalidation only clears the current process cache. This is
acceptable for the documented single-instance portfolio deployment.
"""

import re
from collections import OrderedDict
from dataclasses import dataclass
from threading import RLock

from rank_bm25 import BM25Okapi
from sqlalchemy.orm import Session

from backend.db.models import DocumentChunk
from backend.repositories.document_chunk_repository import (
    get_chunks_for_organization,
)

_WORD_PATTERN = re.compile(r"\w+")
_MAX_CACHED_INDEXES = 64


@dataclass(frozen=True, slots=True)
class BM25Chunk:
    """Detached, immutable chunk data safe to retain in the process cache."""

    id: int
    document_id: int
    organization_id: int
    chunk_index: int
    text: str
    page_start: int | None
    page_end: int | None


class BM25Index:
    def __init__(self, chunks: list[BM25Chunk]):
        self.chunks = list(chunks)
        corpus = [self._tokenize(chunk.text) for chunk in self.chunks]
        self.corpus_tokens = corpus
        self.bm25 = BM25Okapi(corpus) if corpus else None
        self._chunk_index_by_id = {
            chunk.id: i for i, chunk in enumerate(self.chunks)
        }
        self._document_id_by_chunk_index = [
            chunk.document_id for chunk in self.chunks
        ]

    @staticmethod
    def _tokenize(text: str) -> list[str]:
        return _WORD_PATTERN.findall(text.lower())

    def search(
        self,
        query: str,
        limit: int,
        document_ids: list[int] | None = None,
    ) -> list[tuple[BM25Chunk, float]]:
        if self.bm25 is None:
            return []

        query_tokens = self._tokenize(query)
        if not query_tokens:
            return []

        scores = self.bm25.get_scores(query_tokens)
        query_terms = set(query_tokens)

        if document_ids is None:
            candidates = (
                (chunk, float(score))
                for chunk, score, tokens in zip(
                    self.chunks, scores, self.corpus_tokens,
                )
                if query_terms.intersection(tokens)
            )
        else:
            allowed = set(document_ids)
            candidates = (
                (self.chunks[i], float(scores[i]))
                for i, doc_id in enumerate(self._document_id_by_chunk_index)
                if doc_id in allowed
                and query_terms.intersection(self.corpus_tokens[i])
            )

        ranked = sorted(candidates, key=lambda item: item[1], reverse=True)
        return ranked[:limit]


_cache: "OrderedDict[int, BM25Index]" = OrderedDict()
_lock = RLock()


def invalidate_bm25_index(organization_id: int) -> None:
    with _lock:
        _cache.pop(organization_id, None)


def _evict_locked_if_needed() -> None:
    """Evict the least-recently used cache entry over the LRU cap."""
    while len(_cache) > _MAX_CACHED_INDEXES:
        _cache.popitem(last=False)


def get_bm25_index(db: Session, organization_id: int) -> BM25Index:
    with _lock:
        index = _cache.get(organization_id)
        if index is not None:
            _cache.move_to_end(organization_id)
            return index

        rows = get_chunks_for_organization(
            db=db,
            organization_id=organization_id,
        )
        # Copy scalar values while the session is alive; never cache ORM rows.
        chunks = [
            BM25Chunk(
                id=row.id,
                document_id=row.document_id,
                organization_id=row.organization_id,
                chunk_index=row.chunk_index,
                text=row.text,
                page_start=row.page_start,
                page_end=row.page_end,
            )
            for row in rows
        ]
        index = BM25Index(chunks)
        _cache[organization_id] = index
        _evict_locked_if_needed()
        return index
