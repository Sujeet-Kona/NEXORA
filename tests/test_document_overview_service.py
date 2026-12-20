from backend.services.document_overview_service import build_document_overview


def test_document_overview_is_bounded_and_extractive():
    source = (
        "Transformers use self-attention to mix token information. "
        "Positional encodings represent token order. "
        "The encoder contains attention and feed-forward layers."
    )
    summary, topics = build_document_overview(
        source,
        max_summary_chars=85,
        max_sentences=3,
        max_topics=12,
    )

    assert summary
    assert len(summary) <= 85
    assert "Transformers use self-attention" in summary
    assert len(topics) <= 12
    assert "transformers" in topics
    assert "self-attention" in topics


def test_document_overview_handles_empty_and_whitespace_text():
    assert build_document_overview("") == (None, [])
    assert build_document_overview("  \n  ") == (None, [])


def test_document_overview_is_deterministic():
    text = (
        "Machine learning models learn patterns from data. "
        "Neural networks contain connected layers. "
        "Training updates model parameters using gradients."
    )
    assert build_document_overview(text) == build_document_overview(text)
