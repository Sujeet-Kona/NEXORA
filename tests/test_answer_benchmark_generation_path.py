from types import SimpleNamespace

from backend.evaluation import answer_benchmark
from backend.db.models import Document


def test_answer_benchmark_uses_active_generation_chunks(monkeypatch):
    document = SimpleNamespace(id=41, name="policy.pdf")
    active_chunks = [
        SimpleNamespace(
            id=501,
            document_id=41,
            chunk_index=0,
            text="annual leave policy",
        )
    ]

    class FakeQuery:
        def filter(self, *args, **kwargs):
            return self

        def all(self):
            return [document]

    class FakeDB:
        def __init__(self):
            self.closed = False

        def query(self, model):
            assert model is Document
            return FakeQuery()

        def close(self):
            self.closed = True

    db = FakeDB()
    captured = {}

    monkeypatch.setattr(answer_benchmark, "SessionLocal", lambda: db)
    monkeypatch.setattr(answer_benchmark, "EmbeddingService", lambda: object())
    monkeypatch.setattr(answer_benchmark, "QdrantRepository", lambda: object())
    monkeypatch.setattr(answer_benchmark, "LocalStorage", lambda path: object())
    monkeypatch.setattr(
        answer_benchmark,
        "OllamaLLMClient",
        lambda: SimpleNamespace(
            model="test-model",
            num_predict=128,
            think=False,
            timeout=30,
        ),
    )
    monkeypatch.setattr(
        answer_benchmark,
        "create_user",
        lambda **kwargs: SimpleNamespace(id=9),
    )
    monkeypatch.setattr(
        answer_benchmark,
        "create_organization_service",
        lambda **kwargs: SimpleNamespace(id=19),
    )
    monkeypatch.setattr(answer_benchmark, "seed_live_corpus", lambda **kwargs: None)
    monkeypatch.setattr(answer_benchmark, "load_cases", lambda: [])
    monkeypatch.setattr(answer_benchmark, "load_negative_cases", lambda: [])
    monkeypatch.setattr(
        answer_benchmark,
        "get_active_generation_chunks",
        lambda **kwargs: active_chunks,
    )

    def run_configuration(label, top_k, **kwargs):
        captured[label] = kwargs["chunks"]
        return {"label": label}

    monkeypatch.setattr(answer_benchmark, "run_configuration", run_configuration)
    monkeypatch.setattr(answer_benchmark, "print_comparison", lambda results: None)
    monkeypatch.setattr(answer_benchmark, "cleanup_live_corpus", lambda **kwargs: None)

    answer_benchmark.run()

    assert len(captured) == 2
    assert all(chunks is active_chunks for chunks in captured.values())
    assert db.closed is True


def test_answer_benchmark_normalizes_ground_truth_ids_for_source_comparison(
    monkeypatch,
):
    chunk = SimpleNamespace(
        id=501,
        document_id=41,
        chunk_index=0,
        text="annual leave policy",
        page_start=1,
        page_end=1,
        organization_id=19,
    )
    monkeypatch.setattr(
        answer_benchmark,
        "ground_truth_chunk_ids",
        lambda corpus, case: {"501"},
    )

    relevant = answer_benchmark._relevant_chunk_ids(
        [chunk],
        {41: "policy.pdf"},
        SimpleNamespace(question="annual leave"),
    )

    assert relevant == {501}
