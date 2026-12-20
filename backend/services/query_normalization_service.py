"""Conservative, tenant-scoped spelling correction for retrieval queries.

The vocabulary cache stores only detached terms and is invalidated after
searchable document state changes. Cache keys include tenant and document
scope; entries are bounded and expire to limit stale state in long-lived
single-process deployments.
"""

from collections import OrderedDict
from dataclasses import dataclass
from difflib import SequenceMatcher, get_close_matches
import re
from threading import RLock
import time

from sqlalchemy.orm import Session

from backend.repositories.document_chunk_repository import (
    get_chunks_for_organization,
)
from backend.repositories.document_generation_repository import (
    get_active_generation_chunks,
    get_legacy_document_ids,
)

_TOKEN_PATTERN = re.compile(r"\b[\w'-]+\b", re.UNICODE)
_WORD_PATTERN = re.compile(r"\w+", re.UNICODE)
_MIN_SIMILARITY = 0.84
_CACHE_TTL_SECONDS = 30.0
_MAX_CACHED_VOCABULARIES = 64
_PROTECTED_QUERY_WORDS = {
    "a", "about", "an", "and", "are", "as", "at", "be", "can",
    "compare", "could", "describe", "did", "do", "does", "explain",
    "for", "from", "give", "has", "have", "how", "i", "in", "into",
    "is", "it", "its", "key", "me", "my", "of", "on", "or", "our",
    "please", "purpose", "show", "summarize", "tell", "that", "the",
    "their", "them", "these", "this", "those", "to", "topic", "topics",
    "used", "uses", "using", "was", "what", "when", "where", "which",
    "who", "why", "with", "would", "you", "your",
}

@dataclass(frozen=True, slots=True)
class _VocabularySnapshot:
    words: frozenset[str]
    words_by_length: dict[int, tuple[str, ...]]


_vocabulary_cache: OrderedDict[
    tuple[int, tuple[int, ...] | None],
    tuple[float, _VocabularySnapshot],
] = OrderedDict()
_cache_epochs: dict[int, int] = {}
_cache_lock = RLock()


def _tokens(text: str) -> set[str]:
    return {
        token.lower()
        for token in _WORD_PATTERN.findall(text)
        if token.isalpha()
    }


def _is_single_adjacent_transposition(source: str, target: str) -> bool:
    if len(source) != len(target):
        return False

    mismatches = [
        index
        for index, (left, right) in enumerate(zip(source, target))
        if left != right
    ]
    if len(mismatches) != 2:
        return False

    first, second = mismatches
    return (
        second == first + 1
        and source[first] == target[second]
        and source[second] == target[first]
    )


def _build_vocabulary_snapshot(vocabulary: set[str]) -> _VocabularySnapshot:
    words = frozenset(word.lower() for word in vocabulary)
    buckets: dict[int, list[str]] = {}
    for word in words:
        buckets.setdefault(len(word), []).append(word)
    return _VocabularySnapshot(
        words=words,
        words_by_length={
            length: tuple(sorted(values))
            for length, values in buckets.items()
        },
    )


def normalize_query(
    query: str,
    vocabulary: set[str] | frozenset[str] | _VocabularySnapshot,
) -> str:
    """Correct clear misspellings using only the supplied corpus vocabulary."""
    if not query or not vocabulary:
        return query

    snapshot = vocabulary if isinstance(vocabulary, _VocabularySnapshot) else None
    normalized_vocabulary = (
        snapshot.words
        if snapshot is not None
        else frozenset(word.lower() for word in vocabulary)
    )

    def replace_token(match: re.Match[str]) -> str:
        original = match.group(0)
        token = original.lower()
        if (
            not token.isalpha()
            or token in normalized_vocabulary
            or token in _PROTECTED_QUERY_WORDS
            or (original.isupper() and len(original) > 1)
            or (len(original) > 1 and original[1:] != original[1:].lower())
        ):
            return original

        repeated_runs = list(re.finditer(r"(.)\1+", token))
        collapsed = re.sub(r"(.)\1+", r"\1", token)
        if (
            collapsed in normalized_vocabulary
            and (
                len(repeated_runs) >= 2
                or any(len(run.group(0)) >= 3 for run in repeated_runs)
            )
        ):
            replacement = collapsed
        else:
            if len(token) < 3:
                return original
            candidate_vocabulary = normalized_vocabulary
            if snapshot is not None:
                candidate_vocabulary = tuple(
                    word
                    for length in range(max(1, len(token) - 2), len(token) + 3)
                    for word in snapshot.words_by_length.get(length, ())
                )
            candidates = get_close_matches(
                token,
                candidate_vocabulary,
                n=2,
                cutoff=0.80,
            )
            if not candidates:
                return original

            replacement = candidates[0]
            first_score = SequenceMatcher(None, token, replacement).ratio()
            is_transposition = _is_single_adjacent_transposition(
                token,
                replacement,
            )
            if first_score < _MIN_SIMILARITY and not is_transposition:
                return original

            if len(candidates) > 1:
                second_score = SequenceMatcher(
                    None,
                    token,
                    candidates[1],
                ).ratio()
                if first_score - second_score < 0.04:
                    return original

        if original[:1].isupper():
            return replacement.capitalize()
        return replacement

    return _TOKEN_PATTERN.sub(replace_token, query)


def invalidate_query_vocabulary(organization_id: int) -> None:
    """Invalidate all cached vocabulary scopes for one organization."""
    with _cache_lock:
        _cache_epochs[organization_id] = _cache_epochs.get(organization_id, 0) + 1
        stale_keys = [
            key for key in _vocabulary_cache
            if key[0] == organization_id
        ]
        for key in stale_keys:
            _vocabulary_cache.pop(key, None)


def _load_tenant_vocabulary(
    *,
    db: Session,
    organization_id: int,
    document_ids: list[int] | None,
) -> _VocabularySnapshot:
    active_chunks = get_active_generation_chunks(
        db=db,
        organization_id=organization_id,
        document_ids=document_ids,
    )
    legacy_ids = get_legacy_document_ids(
        db=db,
        organization_id=organization_id,
        document_ids=document_ids,
    )

    vocabulary: set[str] = set()
    for chunk in active_chunks:
        vocabulary.update(_tokens(chunk.text))

    if legacy_ids:
        legacy_chunks = get_chunks_for_organization(
            db=db,
            organization_id=organization_id,
        )
        allowed_legacy_ids = set(legacy_ids)
        for chunk in legacy_chunks:
            if chunk.document_id in allowed_legacy_ids:
                vocabulary.update(_tokens(chunk.text))

    return _build_vocabulary_snapshot(vocabulary)


def normalize_query_for_tenant(
    *,
    db: Session,
    organization_id: int,
    query: str,
    document_ids: list[int] | None = None,
) -> str:
    """Normalize against searchable tenant vocabulary with bounded caching."""
    if not query or not query.strip() or document_ids == []:
        return query

    document_scope = (
        None
        if document_ids is None
        else tuple(sorted(set(document_ids)))
    )
    cache_key = (organization_id, document_scope)
    now = time.monotonic()

    cached_vocabulary = None
    with _cache_lock:
        cached = _vocabulary_cache.get(cache_key)
        if cached is not None and now - cached[0] < _CACHE_TTL_SECONDS:
            _vocabulary_cache.move_to_end(cache_key)
            cached_vocabulary = cached[1]
        else:
            if cached is not None:
                _vocabulary_cache.pop(cache_key, None)
            epoch = _cache_epochs.get(organization_id, 0)

    if cached_vocabulary is not None:
        return normalize_query(query, cached_vocabulary)

    vocabulary = _load_tenant_vocabulary(
        db=db,
        organization_id=organization_id,
        document_ids=document_ids,
    )

    with _cache_lock:
        if _cache_epochs.get(organization_id, 0) == epoch:
            current = _vocabulary_cache.get(cache_key)
            if current is not None and time.monotonic() - current[0] < _CACHE_TTL_SECONDS:
                vocabulary = current[1]
            else:
                _vocabulary_cache[cache_key] = (time.monotonic(), vocabulary)
                _vocabulary_cache.move_to_end(cache_key)
                while len(_vocabulary_cache) > _MAX_CACHED_VOCABULARIES:
                    _vocabulary_cache.popitem(last=False)

    return normalize_query(query, vocabulary)
