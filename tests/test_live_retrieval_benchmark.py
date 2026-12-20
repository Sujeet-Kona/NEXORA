from types import SimpleNamespace

from backend.evaluation import benchmark


def test_live_benchmark_seeds_documents_through_generation_processor(
    monkeypatch,
    tmp_path,
):
    corpus_file = tmp_path / "sample.pdf"
    corpus_file.write_bytes(b"%PDF-test")
    monkeypatch.setattr(benchmark, "BENCHMARK_DATA_DIR", tmp_path)

    document = SimpleNamespace(
        id=23,
        status="PENDING",
        storage_key=None,
        active_generation_id="generation-23",
    )
    calls = {}

    class FakeStorage:
        def save(self, organization_id, document_id, filename, content):
            calls["saved"] = (organization_id, document_id, filename, content)
            return "organizations/17/23/sample.pdf"

    class FakeDB:
        def refresh(self, value):
            calls["refreshed"] = value

    def create_pending(**kwargs):
        calls["created"] = kwargs
        return document

    monkeypatch.setattr(
        benchmark,
        "create_document_pending",
        create_pending,
    )

    def finalize_upload(**kwargs):
        calls["finalized"] = kwargs
        document.storage_key = kwargs["storage_key"]

    def process_generation(**kwargs):
        calls["processed"] = kwargs
        document.status = "READY"
        return True

    monkeypatch.setattr(benchmark, "finalize_document_upload", finalize_upload)
    monkeypatch.setattr(
        benchmark,
        "process_document_generation",
        process_generation,
    )

    benchmark.seed_live_corpus(
        db=FakeDB(),
        storage=FakeStorage(),
        embedding_service=object(),
        qdrant_repository=object(),
        organization_id=17,
        user_id=9,
    )

    assert calls["created"]["organization_id"] == 17
    assert calls["created"]["uploaded_by"] == 9
    assert calls["processed"]["document_id"] == 23
    assert calls["finalized"]["storage_key"] == document.storage_key
    assert document.status == "READY"
    assert calls["refreshed"] is document


def test_live_benchmark_uses_normalized_generation_aware_retrieval(monkeypatch):
    document = SimpleNamespace(id=31, name="policy.pdf")
    active_chunk = SimpleNamespace(
        id=101,
        document_id=31,
        text="annual leave policy",
    )
    candidate = SimpleNamespace(chunk_id=101)
    case = SimpleNamespace(question="wha isss annual leav")

    class FakeQuery:
        def filter(self, *args, **kwargs):
            return self

        def all(self):
            return [document]

    class FakeDB:
        def __init__(self):
            self.closed = False

        def query(self, model):
            return FakeQuery()

        def close(self):
            self.closed = True

    db = FakeDB()
    captured = {}

    class DenseRetriever:
        def __init__(self, *args, **kwargs):
            pass

        def retrieve(self, **kwargs):
            captured["dense"] = kwargs
            return [candidate]

    class LexicalRetriever:
        def __init__(self, *args, **kwargs):
            pass

        def retrieve(self, **kwargs):
            captured["lexical"] = kwargs
            return [candidate]

    monkeypatch.setattr(benchmark, "SessionLocal", lambda: db)
    monkeypatch.setattr(benchmark, "EmbeddingService", lambda: object())
    monkeypatch.setattr(benchmark, "QdrantRepository", lambda: object())
    monkeypatch.setattr(benchmark, "LocalStorage", lambda path: object())
    monkeypatch.setattr(
        benchmark,
        "create_user",
        lambda **kwargs: SimpleNamespace(id=7),
    )
    monkeypatch.setattr(
        benchmark,
        "create_organization_service",
        lambda **kwargs: SimpleNamespace(id=17),
    )
    monkeypatch.setattr(benchmark, "seed_live_corpus", lambda **kwargs: None)
    monkeypatch.setattr(benchmark, "load_cases", lambda: [case])
    monkeypatch.setattr(
        benchmark,
        "get_active_generation_chunks",
        lambda **kwargs: [active_chunk],
    )
    def normalize_query(**kwargs):
        captured["normalized_input"] = kwargs["query"]
        return "normalized query"

    monkeypatch.setattr(
        benchmark,
        "normalize_query_for_tenant",
        normalize_query,
    )
    monkeypatch.setattr(benchmark, "ActiveGenerationDenseRetriever", DenseRetriever)
    monkeypatch.setattr(
        benchmark,
        "ActiveGenerationLexicalRetriever",
        LexicalRetriever,
    )
    monkeypatch.setattr(
        benchmark,
        "ground_truth_chunk_ids",
        lambda chunks, value: {"101"},
    )
    monkeypatch.setattr(
        benchmark,
        "_rrf_fuse",
        lambda rankings: [SimpleNamespace(chunk=candidate)],
    )
    monkeypatch.setattr(benchmark, "get_reranker", lambda: object())

    def hybrid(**kwargs):
        captured["hybrid"] = kwargs
        return [candidate]

    monkeypatch.setattr(benchmark, "hybrid_retrieve_chunks", hybrid)
    monkeypatch.setattr(benchmark, "print_summary", lambda results: None)
    monkeypatch.setattr(benchmark, "cleanup_live_corpus", lambda **kwargs: None)

    benchmark.run_live()

    assert captured["normalized_input"] == case.question
    assert captured["dense"]["query"] == "normalized query"
    assert captured["lexical"]["query"] == "normalized query"
    assert captured["dense"]["active_chunks"] == [active_chunk]
    assert captured["lexical"]["active_chunks"] == [active_chunk]
    assert captured["hybrid"]["query"] == "normalized query"
    assert captured["hybrid"]["use_active_generations"] is True
    assert db.closed is True
