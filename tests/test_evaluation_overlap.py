from types import SimpleNamespace

import backend.evaluation.dataset as dataset


def test_build_corpus_chunks_passes_configured_chunk_size_and_overlap(
    tmp_path,
    monkeypatch,
):
    document_path = tmp_path / "holdout_fixture.docx"
    document_path.write_bytes(b"fixture bytes")
    monkeypatch.setattr(dataset, "BENCHMARK_DATA_DIR", tmp_path)
    monkeypatch.setattr(
        dataset,
        "extract_document",
        lambda **kwargs: SimpleNamespace(text="fixture document"),
    )

    captured = {}

    def split_document(document, *, chunk_size, chunk_overlap):
        captured["document"] = document
        captured["chunk_size"] = chunk_size
        captured["chunk_overlap"] = chunk_overlap
        return [
            SimpleNamespace(
                text="fixture evidence",
                page_start=1,
                page_end=1,
            )
        ]

    monkeypatch.setattr(dataset, "split_document", split_document)

    chunks = dataset.build_corpus_chunks(
        chunk_size=2400,
        chunk_overlap=250,
    )

    assert captured["chunk_size"] == 2400
    assert captured["chunk_overlap"] == 250
    assert len(chunks) == 1
    assert chunks[0].document_name == "holdout_fixture.docx"
    assert chunks[0].text == "fixture evidence"
