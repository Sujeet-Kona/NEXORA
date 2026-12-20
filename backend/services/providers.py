from functools import lru_cache
from threading import Lock

from backend.repositories.qdrant_repository import QdrantRepository
from backend.services.embedding_service import EmbeddingService
from backend.services.llm.base import LLMClient
from backend.services.llm.provider import build_llm_client


_embedding_service_lock = Lock()


@lru_cache(maxsize=1)
def _get_embedding_service() -> EmbeddingService:
    return EmbeddingService()


def get_embedding_service() -> EmbeddingService:
    # Avoid taking a process-wide lock on every retrieval after initialization.
    if _get_embedding_service.cache_info().currsize:
        return _get_embedding_service()

    # functools.lru_cache protects its dictionary but may execute the wrapped
    # constructor more than once on simultaneous first calls. Serialize misses.
    with _embedding_service_lock:
        return _get_embedding_service()


def _clear_embedding_service_cache() -> None:
    with _embedding_service_lock:
        _get_embedding_service.cache_clear()


# Preserve the cache-control hook used by tests and local maintenance scripts.
get_embedding_service.cache_clear = _clear_embedding_service_cache


@lru_cache(maxsize=1)
def get_qdrant_repository() -> QdrantRepository:
    return QdrantRepository()


@lru_cache(maxsize=1)
def get_llm_client() -> LLMClient:
    return build_llm_client()
