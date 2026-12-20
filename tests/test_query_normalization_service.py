from types import SimpleNamespace

from backend.services.query_normalization_service import (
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


def test_preserves_correct_terms_and_technical_tokens():
    vocabulary = {
        "what", "is", "transformer", "attention", "multi", "head",
    }
    query = "What is Transformer self-attention with Q/K/V, BERT, and RoPE?"

    assert normalize_query(query, vocabulary) == query


def test_does_not_guess_when_vocabulary_has_no_close_match():
    query = "explain quxplorification"

    assert normalize_query(query, {"transformer", "attention"}) == query


def test_tenant_vocabulary_uses_only_active_and_legacy_documents(
    monkeypatch,
):
    import backend.services.query_normalization_service as service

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
