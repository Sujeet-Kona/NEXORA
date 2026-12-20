from types import SimpleNamespace

from backend.services.query_normalization_service import (
    invalidate_query_vocabulary,
    normalize_query,
    normalize_query_for_tenant,
)


def test_corrects_common_typing_errors_from_document_vocabulary():
    vocabulary = {"what", "is", "self", "attention", "transformer"}

    assert normalize_query(
        "wha isss self attenttions?",
        vocabulary,
    ) == "what is self attention?"
    assert normalize_query(
        "what is transformerrrrrrrrrr?",
        vocabulary,
    ) == "what is transformer?"


def test_corrects_adjacent_transposition_and_multiple_repeated_runs():
    vocabulary = {"transformer"}

    assert normalize_query(
        "tarnsformer transfommerr",
        vocabulary,
    ) == "transformer transformer"


def test_preserves_correct_terms_and_technical_tokens():
    vocabulary = {
        "what", "is", "transformer", "attention", "multi", "head",
    }
    query = "What is Transformer self-attention with Q/K/V, BERT, and RoPE?"

    assert normalize_query(query, vocabulary) == query
    assert normalize_query(
        "TRANSFOMRER BERT",
        vocabulary,
    ) == "TRANSFOMRER BERT"


def test_does_not_guess_when_vocabulary_has_no_close_match():
    query = "explain quxplorification"

    assert normalize_query(query, {"transformer", "attention"}) == query


def test_tenant_vocabulary_uses_only_active_and_legacy_documents(
    monkeypatch,
):
    import backend.services.query_normalization_service as service

    invalidate_query_vocabulary(7)
    calls = {}
    monkeypatch.setattr(
        service,
        "get_active_generation_chunks",
        lambda **kwargs: [SimpleNamespace(text="transformer attention")],
    )
    monkeypatch.setattr(
        service,
        "get_legacy_document_ids",
        lambda **kwargs: [12],
    )

    def legacy_chunks(**kwargs):
        calls.update(kwargs)
        return [
            SimpleNamespace(document_id=12, text="encoder decoder"),
            SimpleNamespace(document_id=99, text="secretword unrelated"),
        ]

    monkeypatch.setattr(service, "get_chunks_for_organization", legacy_chunks)

    normalized = normalize_query_for_tenant(
        db=object(),
        organization_id=7,
        query="what is transformerrrrrr?",
        document_ids=[12],
    )

    assert normalized == "what is transformer?"
    assert calls["organization_id"] == 7
    assert normalize_query_for_tenant(
        db=object(),
        organization_id=7,
        query="secretwrod",
        document_ids=[12],
    ) == "secretwrod"


def test_tenant_vocabulary_is_cached_until_explicit_invalidation(monkeypatch):
    import backend.services.query_normalization_service as service

    invalidate_query_vocabulary(41)
    calls = {"active": 0, "legacy_ids": 0, "legacy_chunks": 0}

    def active_chunks(**kwargs):
        calls["active"] += 1
        return [SimpleNamespace(text="transformer attention")]

    def legacy_ids(**kwargs):
        calls["legacy_ids"] += 1
        return []

    def legacy_chunks(**kwargs):
        calls["legacy_chunks"] += 1
        return []

    monkeypatch.setattr(service, "get_active_generation_chunks", active_chunks)
    monkeypatch.setattr(service, "get_legacy_document_ids", legacy_ids)
    monkeypatch.setattr(service, "get_chunks_for_organization", legacy_chunks)

    for _ in range(3):
        assert normalize_query_for_tenant(
            db=object(),
            organization_id=41,
            query="transfomrer",
        ) == "transformer"

    assert calls == {"active": 1, "legacy_ids": 1, "legacy_chunks": 0}

    invalidate_query_vocabulary(41)
    assert normalize_query_for_tenant(
        db=object(),
        organization_id=41,
        query="transfomrer",
    ) == "transformer"
    assert calls == {"active": 2, "legacy_ids": 2, "legacy_chunks": 0}


def test_vocabulary_cache_isolated_by_organization(monkeypatch):
    import backend.services.query_normalization_service as service

    invalidate_query_vocabulary(51)
    invalidate_query_vocabulary(52)

    def active_chunks(**kwargs):
        if kwargs["organization_id"] == 51:
            return [SimpleNamespace(text="transformer")]
        return [SimpleNamespace(text="attention")]

    monkeypatch.setattr(service, "get_active_generation_chunks", active_chunks)
    monkeypatch.setattr(service, "get_legacy_document_ids", lambda **kwargs: [])

    assert normalize_query_for_tenant(
        db=object(),
        organization_id=51,
        query="transfomrer",
    ) == "transformer"
    assert normalize_query_for_tenant(
        db=object(),
        organization_id=52,
        query="transfomrer",
    ) == "transfomrer"


def test_cached_vocabulary_limits_fuzzy_candidates_by_token_length(monkeypatch):
    import backend.services.query_normalization_service as service

    snapshot = service._build_vocabulary_snapshot(
        {"transformer", "attention", "policy", "a"}
    )
    original = service.get_close_matches
    captured = {}

    def capture_candidates(word, possibilities, **kwargs):
        captured["words"] = set(possibilities)
        return original(word, possibilities, **kwargs)

    monkeypatch.setattr(service, "get_close_matches", capture_candidates)

    assert normalize_query("tarnsformer", snapshot) == "transformer"
    assert "policy" not in captured["words"]
    assert "a" not in captured["words"]
