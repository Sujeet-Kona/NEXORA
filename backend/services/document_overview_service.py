"""Deterministic, bounded document overview metadata extraction.

The summary is extractive rather than generative: it stores representative
sentences from the already-extracted source text and keyword-like topic terms.
This avoids an extra provider call during ingestion and cannot invent facts.
"""
from __future__ import annotations

import re
from collections import Counter

_WORD = re.compile(r"[a-z][a-z0-9'-]{1,}", re.IGNORECASE)
_SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")
_STOPWORDS = frozenset(
    "about above after again against all also among and any are because been "
    "before being between both but can could did does doing down during each "
    "few for from further had has have having here hers himself his how into "
    "its itself just more most not now off once only other our ours out over "
    "same should some such than that the their theirs them themselves then "
    "there these they this those through too under until very was were what "
    "when where which while who whom why will with would you your".split()
)


def build_document_overview(
    text: str,
    *,
    max_summary_chars: int = 2400,
    max_sentences: int = 6,
    max_topics: int = 12,
) -> tuple[str | None, list[str]]:
    """Return a bounded extractive summary and stable topic terms."""
    if not text or not text.strip():
        return None, []

    sentences = [
        re.sub(r"\s+", " ", item).strip()
        for item in _SENTENCE.split(text)
        if item.strip()
    ]
    selected: list[str] = []
    used = 0
    for sentence in sentences:
        if len(selected) >= max_sentences:
            break
        remaining = max_summary_chars - used
        if remaining <= 0:
            break
        candidate = sentence[:remaining].rstrip()
        if candidate:
            selected.append(candidate)
            used += len(candidate) + 1
        if len(candidate) < len(sentence):
            break

    tokens = [
        token.lower()
        for token in _WORD.findall(text)
        if token.lower() not in _STOPWORDS and not token.isdigit()
    ]
    counts = Counter(tokens)
    first_seen = {
        term: index
        for index, term in enumerate(tokens)
        if term not in first_seen
    } if False else {}
    for index, term in enumerate(tokens):
        first_seen.setdefault(term, index)
    topics = [
        term for term, _count in sorted(
            counts.items(),
            key=lambda item: (-item[1], first_seen[item[0]]),
        )[:max_topics]
    ]
    summary = " ".join(selected).strip() or None
    return summary, topics
