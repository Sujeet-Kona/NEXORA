"""Conservative, tenant-scoped spelling correction for retrieval queries.

Only terms present in the caller's searchable document corpus can be used as
correction targets. This keeps the normalizer offline and prevents one tenant's
vocabulary from influencing another tenant's query processing.
"""

from difflib import SequenceMatcher, get_close_matches
import re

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


def _tokens(text: str) -> set[str]:
    return {
        token.lower()
        for token in _WORD_PATTERN.findall(text)
        if token.isalpha()
    }


def normalize_query(query: str, vocabulary: set[str]) -> str:
    """Correct clear misspellings using only the supplied corpus vocabulary."""
    if not query or not vocabulary:
        return query

    normalized_vocabulary = {word.lower() for word in vocabulary}

    def replace_token(match: re.Match[str]) -> str:
        original = match.group(0)
        token = original.lower()
        if (
            not token.isalpha()
            or token in normalized_vocabulary
            or token in _PROTECTED_QUERY_WORDS
            or (original.isupper() and len(original) <= 6)
            or (len(original) > 1 and original[1:] != original[1:].lower())
        ):
            return original

        # Repeated-key errors are common in natural typing ("transformerrrr").
        collapsed = re.sub(r"(.)\1{2,}", r"\1", token)
        if collapsed in normalized_vocabulary:
            replacement = collapsed
        else:
            # Do not guess at long identifiers, numbers, or very short terms.
            if len(token) < 3 or any(char.isdigit() for char in token):
                return original
            candidates = get_close_matches(
                token,
                normalized_vocabulary,
                n=2,
                cutoff=_MIN_SIMILARITY,
            )
            if not candidates:
                return original
            replacement = candidates[0]
            if len(candidates) > 1:
                first_score = SequenceMatcher(None, token, candidates[0]).ratio()
                second_score = SequenceMatcher(None, token, candidates[1]).ratio()
                # Ambiguous corrections are more harmful than a missed typo.
                if first_score - second_score < 0.04:
                    return original

        if original.isupper():
            return replacement.upper()
        if original[:1].isupper():
            return replacement.capitalize()
        return replacement

    return _TOKEN_PATTERN.sub(replace_token, query)


def normalize_query_for_tenant(
    *,
    db: Session,
    organization_id: int,
    query: str,
    document_ids: list[int] | None = None,
) -> str:
    """Build a vocabulary from this tenant's currently searchable documents."""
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

    vocabulary = set()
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

    return normalize_query(query, vocabulary)
