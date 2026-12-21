import pytest

from backend.core.exceptions import LLMGenerationError
from backend.services.generation_service import NO_CONTEXT_ANSWER
from backend.services.llm.base import LLMUsage
from backend.services.rag_service import answer_question, stream_answer_question
from backend.services.retrieval_service import RetrievedChunk


class FakeLLM:
    last_usage = LLMUsage(input_tokens=100, output_tokens=20, total_tokens=120)

    def generate(self, *, system_prompt: str, user_prompt: str) -> str:
        return "Employees receive 20 days of annual leave per year."


def make_chunk():
    return RetrievedChunk(chunk_id=101, document_id=7, organization_id=2, chunk_index=0, text="Employees receive 20 days of annual leave per year.", score=0.91, page_start=2, page_end=2, document_name="leave_policy.pdf")


def fake_retrieve(**kwargs):
    return [make_chunk()]


def test_answer_question_orchestrates_retrieval_and_generation():
    result = answer_question(db=None, organization_id=2, question="How many annual leave days do employees receive?", embedding_service=None, qdrant_repository=None, llm_client=FakeLLM(), retrieve_fn=fake_retrieve)
    assert result.answer == "Employees receive 20 days of annual leave per year."
    assert len(result.sources) == 1
    assert result.sources[0].chunk_id == 101
    assert result.timing.retrieval_ms >= 0.0
    assert result.timing.generation_ms >= 0.0
    assert result.timing.total_ms >= result.timing.generation_ms
    assert result.usage == FakeLLM.last_usage


def test_answer_question_forwards_document_ids():
    captured = {}
    def capture_retrieve(**kwargs):
        captured.update(kwargs)
        return [make_chunk()]
    result = answer_question(db=None, organization_id=2, question="How many annual leave days do employees receive?", embedding_service=None, qdrant_repository=None, llm_client=FakeLLM(), retrieve_fn=capture_retrieve, document_ids=[42])
    assert result.sources[0].chunk_id == 101
    assert captured["document_ids"] == [42]
    assert captured["organization_id"] == 2


class FakeStreamLLM:
    def __init__(self, deltas=None, error=None, usage=None):
        self.deltas = deltas or []
        self.error = error
        self.called = False
        self.last_usage = usage
        self.user_prompts = []

    def stream(self, *, system_prompt: str, user_prompt: str):
        self.called = True
        self.user_prompts.append(user_prompt)
        if self.error is not None:
            raise self.error
        yield from self.deltas


def empty_retrieve(**kwargs):
    return []


def collect_stream(**overrides):
    params = {"db": None, "organization_id": 2, "question": "How many annual leave days?", "embedding_service": None, "qdrant_repository": None, "llm_client": FakeStreamLLM(), "retrieve_fn": fake_retrieve}
    params.update(overrides)
    return list(stream_answer_question(**params))


def test_stream_emits_tokens_then_done_with_timing_and_usage():
    usage = LLMUsage(input_tokens=80, output_tokens=15, total_tokens=95)
    llm = FakeStreamLLM(deltas=["Employees receive 20 days ", "of annual leave per year [1]."], usage=usage)
    events = collect_stream(llm_client=llm)
    assert [event["type"] for event in events] == ["token", "token", "done"]
    done = events[-1]
    assert done["answer"] == "Employees receive 20 days of annual leave per year [1]."
    assert done["sources"][0].chunk_id == 101
    assert done["timing"]["retrieval_ms"] >= 0.0
    assert done["timing"]["generation_ms"] >= 0.0
    assert done["timing"]["ttft_ms"] >= 0.0
    assert done["timing"]["total_ms"] >= done["timing"]["ttft_ms"]
    assert done["usage"] == usage


def test_stream_final_answer_strips_out_of_range_markers():
    llm = FakeStreamLLM(deltas=["Leave is 20 days [1] and a bonus [3]."])
    events = collect_stream(llm_client=llm)
    assert events[-1]["answer"] == "Leave is 20 days [1] and a bonus."


def test_stream_refuses_without_grounded_context():
    llm = FakeStreamLLM(deltas=["should not be used"])
    events = collect_stream(llm_client=llm, retrieve_fn=empty_retrieve)
    assert [event["type"] for event in events] == ["token", "done"]
    assert events[0]["delta"] == NO_CONTEXT_ANSWER
    assert events[-1]["answer"] == NO_CONTEXT_ANSWER
    assert events[-1]["sources"] == []
    assert events[-1]["usage"] is None
    assert llm.called is False


def test_stream_emits_error_event_when_llm_fails():
    llm = FakeStreamLLM(error=LLMGenerationError("Ollama exploded"))
    events = collect_stream(llm_client=llm)
    assert events[-1]["type"] == "error"
    assert events[-1]["detail"] == "LLM provider request failed"


def test_stream_emits_error_when_answer_is_blank():
    llm = FakeStreamLLM(deltas=["", "   "])
    events = collect_stream(llm_client=llm)
    assert events[-1]["type"] == "error"


def test_stream_validates_question_eagerly():
    with pytest.raises(ValueError, match="Question cannot be empty"):
        stream_answer_question(db=None, organization_id=2, question="   ", embedding_service=None, qdrant_repository=None, llm_client=FakeStreamLLM(), retrieve_fn=fake_retrieve)


def test_stream_tokens_never_expose_out_of_range_markers():
    llm = FakeStreamLLM(deltas=["Leave is 20 days [1] and a bonus", " [", "3", "]."])
    events = collect_stream(llm_client=llm)
    streamed = "".join(event["delta"] for event in events if event["type"] == "token")
    assert "[3]" not in streamed
    assert "[1]" in streamed
    assert events[-1]["answer"] == "Leave is 20 days [1] and a bonus."
    assert streamed == events[-1]["answer"]

def test_default_rag_retrieval_merges_active_and_legacy_results(monkeypatch):
    import backend.services.rag_service as rag_service

    active = make_chunk()
    legacy = RetrievedChunk(chunk_id=202, document_id=8, organization_id=2, chunk_index=1, text="legacy text", score=0.87, page_start=3, page_end=3, document_name="legacy.pdf")
    calls = []
    monkeypatch.setattr(rag_service, "get_legacy_document_ids", lambda **kwargs: [8])

    def retrieve(**kwargs):
        calls.append(kwargs)
        return [active] if kwargs["use_active_generations"] else [legacy]


    monkeypatch.setattr(rag_service, "hybrid_retrieve_chunks", retrieve)
    result = answer_question(db=None, organization_id=2, question="policy", embedding_service=None, qdrant_repository=None, llm_client=FakeLLM(), retrieval_limit=5)
    assert {chunk.document_id for chunk in result.sources} == {7, 8}
    assert len(calls) == 2
    assert calls[1]["document_ids"] == [8]



def test_default_rag_retrieval_falls_back_to_legacy_only_documents(monkeypatch):
    import backend.services.rag_service as rag_service

    captured = []
    monkeypatch.setattr(rag_service, "get_legacy_document_ids", lambda **kwargs: [7, 8])

    def retrieve(**kwargs):
        captured.append(kwargs)
        return [make_chunk()] if kwargs["use_active_generations"] is False else []

    monkeypatch.setattr(rag_service, "hybrid_retrieve_chunks", retrieve)
    response = answer_question(
        db=None,
        organization_id=2,
        question="annual leave",
        embedding_service=None,
        qdrant_repository=None,
        llm_client=FakeLLM(),
    )
    assert response.sources
    assert captured[0]["use_active_generations"] is True
    assert captured[1]["use_active_generations"] is False
    assert captured[1]["document_ids"] == [7, 8]



def test_default_rag_retrieval_uses_active_generations(monkeypatch):
    import backend.services.rag_service as rag_service

    captured = []

    def active_retrieval(**kwargs):
        captured.append(kwargs)
        return [make_chunk()]

    monkeypatch.setattr(rag_service, "hybrid_retrieve_chunks", active_retrieval)
    monkeypatch.setattr(rag_service, "get_legacy_document_ids", lambda **kwargs: [])
    response = answer_question(
        db=None,
        organization_id=2,
        question="annual leave",
        embedding_service=None,
        qdrant_repository=None,
        llm_client=FakeLLM(),
    )
    assert response.sources
    assert captured[-1]["use_active_generations"] is True

    captured.clear()
    events = list(stream_answer_question(
        db=None,
        organization_id=2,
        question="annual leave",
        embedding_service=None,
        qdrant_repository=None,
        llm_client=FakeStreamLLM(deltas=["Leave is 20 days."]),
    ))
    assert events[-1]["type"] == "done"
    assert captured[-1]["use_active_generations"] is True


def test_default_rag_uses_corrected_query_for_retrieval_but_original_for_generation(
    monkeypatch,
):
    import backend.services.rag_service as rag_service

    captured = {}
    monkeypatch.setattr(
        rag_service,
        "normalize_query_for_tenant",
        lambda **kwargs: "what is self attention?",
    )
    monkeypatch.setattr(
        rag_service,
        "get_legacy_document_ids",
        lambda **kwargs: [],
    )

    def retrieve(**kwargs):
        captured["retrieval_query"] = kwargs["query"]
        return [make_chunk()]

    def generate(**kwargs):
        captured["generation_question"] = kwargs["question"]
        return type("Generated", (), {"answer": "grounded", "sources": [make_chunk()]})()

    monkeypatch.setattr(rag_service, "hybrid_retrieve_chunks", retrieve)
    monkeypatch.setattr(rag_service, "generate_answer", generate)

    rag_service.answer_question(
        db=object(),
        organization_id=2,
        question="wha isss self attenttions?",
        embedding_service=None,
        qdrant_repository=None,
        llm_client=FakeLLM(),
    )

    assert captured["retrieval_query"] == "what is self attention?"
    assert captured["generation_question"] == "wha isss self attenttions?"


def test_streaming_default_rag_uses_corrected_query_for_retrieval(monkeypatch):
    import backend.services.rag_service as rag_service

    captured = {}
    monkeypatch.setattr(
        rag_service,
        "normalize_query_for_tenant",
        lambda **kwargs: "what is transformer?",
    )
    monkeypatch.setattr(
        rag_service,
        "get_legacy_document_ids",
        lambda **kwargs: [],
    )

    def retrieve(**kwargs):
        captured["retrieval_query"] = kwargs["query"]
        return [make_chunk()]

    monkeypatch.setattr(rag_service, "hybrid_retrieve_chunks", retrieve)
    llm = FakeStreamLLM(deltas=["A transformer."])
    events = list(
        rag_service.stream_answer_question(
            db=object(),
            organization_id=2,
            question="what is transformerrrrrrrrrr?",
            embedding_service=None,
            qdrant_repository=None,
            llm_client=llm,
        )
    )

    assert captured["retrieval_query"] == "what is transformer?"
    assert "transformerrrrrrrrrr" in llm.user_prompts[0]
    assert events[-1]["type"] == "done"


def test_multi_question_decomposition_is_conservative_and_bounded():
    from backend.services.rag_service import split_multi_question

    parts = split_multi_question(
        "What is a transformer, how does self-attention work, "
        "and why are positional encodings required?"
    )
    assert parts == [
        "What is a transformer",
        "how does self-attention work",
        "why are positional encodings required?",
    ]
    assert split_multi_question("Explain transformers clearly.") == [
        "Explain transformers clearly."
    ]
    assert split_multi_question(
        "Explain RAG. Compare it with fine-tuning."
    ) == ["Explain RAG", "Compare it with fine-tuning."]
    assert split_multi_question(
        "What is the annual leave allowance, who is eligible and "
        "how many days remain after using eight days?"
    ) == [
        "What is the annual leave allowance",
        "who is eligible",
        "how many days remain after using eight days?",
    ]

    assert split_multi_question(
        "  What is RAG?  Compare it with fine-tuning; and is it useful?  "
    ) == [
        "What is RAG",
        "Compare it with fine-tuning",
        "is it useful?",
    ]
    assert split_multi_question(
        "What is RAG, and is it useful?"
    ) == ["What is RAG", "is it useful?"]
    assert split_multi_question(
        "Explain bread and butter."
    ) == ["Explain bread and butter."]
    assert split_multi_question("   ") == []
    assert split_multi_question("What is RAG, , and how does it work?") == [
        "What is RAG",
        "how does it work?",
    ]
    assert len(split_multi_question(
        "What is A, how does B work, why is C needed, "
        "compare D, and identify E?"
    )) <= 4


def test_multi_question_retrieves_each_part_and_deduplicates_sources():
    from backend.services.rag_service import answer_question

    queries = []

    def retrieve(**kwargs):
        queries.append(kwargs["query"])
        return [make_chunk()]

    result = answer_question(
        db=None,
        organization_id=2,
        question=(
            "What is a transformer, how does self-attention work, "
            "and why are positional encodings required?"
        ),
        embedding_service=None,
        qdrant_repository=None,
        llm_client=FakeLLM(),
        retrieve_fn=retrieve,
    )

    assert "What is a transformer" in queries[1]
    assert len(queries) == 3
    assert len(result.sources) == 1
    assert result.sources[0].chunk_id == 101


def test_stream_multi_question_retrieves_each_part_and_keeps_one_done_event():
    queries = []
    llm = FakeStreamLLM(deltas=["Part one [1]. Part two [1]."])

    def retrieve(**kwargs):
        queries.append(kwargs["query"])
        return [make_chunk()]

    events = list(stream_answer_question(
        db=None,
        organization_id=2,
        question="What is RAG, compare it with fine-tuning?",
        embedding_service=None,
        qdrant_repository=None,
        llm_client=llm,
        retrieve_fn=retrieve,
    ))

    assert len(queries) == 2
    assert [event["type"] for event in events].count("done") == 1
    assert events[-1]["sources"][0].chunk_id == 101
    assert "Answer each distinct request separately" in llm.user_prompts[0]


def _seed_active_overview_document(db, email, name, summary, topics):
    from backend.db.models import (
        DocumentGenerationChunk,
        DocumentProcessingGeneration,
        DocumentStatus,
    )
    from backend.repositories.document_repository import create_document
    from tests.document_processing_service_cases import (
        create_organization_service,
        create_user,
    )

    user = create_user(db, email, "RAG Overview Test")
    organization = create_organization_service(
        db=db, name=f"RAG Overview {email}", user_id=user.id
    )
    document = create_document(
        db=db,
        organization_id=organization.id,
        uploaded_by=user.id,
        name=name,
        storage_key=f"overview/{name}",
        content_type="application/pdf",
    )
    generation_id = f"overview-generation-{document.id}"
    document.status = DocumentStatus.READY
    document.active_generation_id = generation_id
    db.add(DocumentProcessingGeneration(
        id=generation_id,
        document_id=document.id,
        organization_id=organization.id,
        attempt_id=f"overview-attempt-{document.id}",
        status="active",
        summary=summary,
        topics=topics,
    ))
    db.flush()
    db.add(DocumentGenerationChunk(
        generation_id=generation_id,
        document_id=document.id,
        organization_id=organization.id,
        chunk_index=0,
        page_start=1,
        page_end=1,
        text=summary,
    ))
    db.commit()
    return organization, document


def test_rag_answers_knowledge_base_overview_from_active_summaries(db):
    organization, document = _seed_active_overview_document(
        db,
        "rag-overview@example.com",
        "transformers.pdf",
        "Transformers use self-attention and positional encodings.",
        ["transformers", "self-attention", "positional"],
    )

    result = answer_question(
        db=db,
        organization_id=organization.id,
        question="Summarise my knowledge base.",
        embedding_service=None,
        qdrant_repository=None,
        llm_client=FakeLLM(),
    )

    assert result.sources
    assert result.sources[0].document_id == document.id
    assert result.sources[0].document_name == "transformers.pdf"
    assert "Transformers use self-attention" in result.sources[0].text


def test_rag_lists_uploaded_documents_without_calling_llm(db):
    organization, _document = _seed_active_overview_document(
        db,
        "rag-inventory@example.com",
        "leave-policy.pdf",
        "Employees receive annual leave.",
        ["leave", "employees"],
    )

    class NoCallLLM:
        last_usage = None

        def generate(self, **kwargs):
            raise AssertionError("Inventory questions must not call the LLM")

    result = answer_question(
        db=db,
        organization_id=organization.id,
        question="What documents have I uploaded?",
        embedding_service=None,
        qdrant_repository=None,
        llm_client=NoCallLLM(),
    )

    assert "leave-policy.pdf" in result.answer
    assert result.sources == []
    assert result.usage is None


def test_topic_to_document_discovery_uses_document_topics(db):
    organization, document = _seed_active_overview_document(
        db,
        "rag-topic@example.com",
        "ml-handbook.pdf",
        "Machine learning models learn patterns from data.",
        ["machine", "learning", "models"],
    )

    result = answer_question(
        db=db,
        organization_id=organization.id,
        question="Which documents discuss machine learning?",
        embedding_service=None,
        qdrant_repository=None,
        llm_client=FakeLLM(),
    )

    assert [source.document_id for source in result.sources] == [document.id]


def test_streamed_knowledge_base_inventory_is_consistent(db):
    organization, _document = _seed_active_overview_document(
        db,
        "rag-stream-inventory@example.com",
        "security.pdf",
        "Access reviews are performed quarterly.",
        ["access", "reviews"],
    )
    events = list(stream_answer_question(
        db=db,
        organization_id=organization.id,
        question="What documents have I uploaded?",
        embedding_service=None,
        qdrant_repository=None,
        llm_client=FakeStreamLLM(),
    ))

    assert [event["type"] for event in events] == ["token", "done"]
    assert "security.pdf" in events[-1]["answer"]
    assert events[-1]["sources"] == []


def test_overview_keeps_previous_active_generation_during_replacement(db):
    from backend.db.models import DocumentStatus

    organization, document = _seed_active_overview_document(
        db,
        "rag-overview-replacement@example.com",
        "existing-policy.pdf",
        "The existing policy allows twenty days of annual leave.",
        ["annual", "leave", "policy"],
    )
    document.status = DocumentStatus.PROCESSING
    db.commit()

    result = answer_question(
        db=db,
        organization_id=organization.id,
        question="Summarise my knowledge base.",
        embedding_service=None,
        qdrant_repository=None,
        llm_client=FakeLLM(),
    )

    assert [source.document_id for source in result.sources] == [document.id]


def test_empty_overview_has_consistent_streamed_and_nonstreamed_answer(db):
    from tests.document_processing_service_cases import (
        create_organization_service,
        create_user,
    )

    user = create_user(db, "empty-overview@example.com", "Empty Overview")
    organization = create_organization_service(
        db=db, name="Empty Overview Org", user_id=user.id
    )
    llm = FakeStreamLLM()
    streamed = list(stream_answer_question(
        db=db,
        organization_id=organization.id,
        question="Summarise my knowledge base.",
        embedding_service=None,
        qdrant_repository=None,
        llm_client=llm,
    ))
    normal = answer_question(
        db=db,
        organization_id=organization.id,
        question="Summarise my knowledge base.",
        embedding_service=None,
        qdrant_repository=None,
        llm_client=FakeLLM(),
    )

    assert streamed[-1]["answer"] == normal.answer
    assert streamed[-1]["sources"] == normal.sources == []
    assert llm.called is False


def test_multi_question_keeps_evidence_from_different_documents():
    retrieved_queries = []

    def retrieve(**kwargs):
        query = kwargs["query"]
        retrieved_queries.append(query)
        if "fine-tuning" not in query.lower():
            return [make_chunk()]
        return [
            RetrievedChunk(
                chunk_id=202,
                document_id=8,
                organization_id=2,
                chunk_index=0,
                text="Fine-tuning updates model parameters using training examples.",
                score=0.89,
                page_start=1,
                page_end=1,
                document_name="fine-tuning.pdf",
            )
        ]

    prompts = []

    class CaptureLLM:
        last_usage = None

        def generate(self, *, system_prompt, user_prompt):
            prompts.append(user_prompt)
            return "RAG is retrieval-augmented generation [1]. Fine-tuning updates parameters [2]."

    result = answer_question(
        db=None,
        organization_id=2,
        question="What is RAG? What is fine-tuning?",
        embedding_service=None,
        qdrant_repository=None,
        llm_client=CaptureLLM(),
        retrieve_fn=retrieve,
    )

    assert len(retrieved_queries) == 2
    assert {source.document_id for source in result.sources} == {7, 8}
    assert "What is RAG — retrieved evidence: [1]" in prompts[0]
    assert "What is fine-tuning? — retrieved evidence: [2]" in prompts[0]


def test_multi_question_marks_unretrieved_part_as_unsupported():
    prompts = []

    class CaptureLLM:
        last_usage = None

        def generate(self, *, system_prompt, user_prompt):
            prompts.append(user_prompt)
            return "RAG is retrieval-augmented generation [1]. Fine-tuning details are unavailable."

    def retrieve(**kwargs):
        if "fine-tuning" in kwargs["query"].lower():
            return []
        return [make_chunk()]

    result = answer_question(
        db=None,
        organization_id=2,
        question="What is RAG? What is fine-tuning?",
        embedding_service=None,
        qdrant_repository=None,
        llm_client=CaptureLLM(),
        retrieve_fn=retrieve,
    )

    assert len(result.sources) == 1
    assert "What is RAG — retrieved evidence: [1]" in prompts[0]
    assert "What is fine-tuning? — retrieved evidence: none" in prompts[0]


def test_streamed_knowledge_base_summary_preserves_document_citations(db):
    organization, document = _seed_active_overview_document(
        db,
        "rag-stream-summary@example.com",
        "transformer-guide.pdf",
        "Transformers use self-attention and positional encodings.",
        ["transformers", "self-attention", "positional"],
    )
    llm = FakeStreamLLM(
        deltas=["Transformers use self-attention [1]."]
    )
    events = list(stream_answer_question(
        db=db,
        organization_id=organization.id,
        question="Summarise my knowledge base.",
        embedding_service=None,
        qdrant_repository=None,
        llm_client=llm,
    ))

    assert events[-1]["type"] == "done"
    assert events[-1]["answer"] == "Transformers use self-attention [1]."
    assert events[-1]["sources"][0].document_id == document.id


def test_inventory_answer_separates_document_rows_with_newlines(monkeypatch):
    import backend.services.rag_service as rag_service

    monkeypatch.setattr(
        rag_service,
        "get_knowledge_base_overview_page",
        lambda *args, **kwargs: {
            "total_documents": 2,
            "documents": [
                {"name": "alpha.pdf", "status": "ready"},
                {"name": "beta.pdf", "status": "ready"},
            ],
        },
    )

    answer = rag_service._overview_inventory_answer(
        db=None,
        organization_id=1,
        document_ids=None,
    )

    assert answer.splitlines() == [
        "Your knowledge base contains 2 document(s):",
        "- alpha.pdf — ready",
        "- beta.pdf — ready",
    ]
