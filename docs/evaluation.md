# Evaluation

NEXORA ships two benchmark harnesses under `backend/evaluation/`.

- `benchmark.py` — retrieval quality. Offline mode evaluates BM25 directly over
  the checked-in corpus without a database or vector store. `--live` seeds the
  production ingestion/indexing path and compares BM25, dense, RRF, and reranked
  retrieval; live mode prints a cleanup proof after removing seeded data.
- `answer_benchmark.py` — end-to-end answer quality (fact, citation, refusal)
  and latency through the live RAG pipeline. It seeds and removes a temporary
  organization and prints a cleanup proof.

## Current evaluation dataset

The current dataset is defined in `backend/evaluation/dataset.py` and combines
policy cases with research-paper cases:

- **16 benchmark documents**
- **220 chunks** in the last measured baseline, before the 2026-12-19 repeated-passage preservation correction
- **60 positive evaluation questions**
- **6 negative evaluation questions**
- Ground truth is based on labeled source documents and anchor text.

The negative cases test that the system refuses unsupported questions rather
than inventing an answer.

## Metrics

- **Recall@k** — fraction of relevant ground-truth chunks present in the top k.
- **Precision@k** — fraction of the top k results that are relevant.
- **MRR** — mean reciprocal rank of the first relevant result.
- **Fact-match rate** — whether the answer contains one of the labeled expected phrases, matched as a whole token sequence (case/whitespace normalized). This avoids substring false positives such as counting `120 days` as `20 days`; it is still a lexical heuristic, not semantic or human evaluation.
- **Citation accuracy** — whether an inline citation index maps to a returned
  source chunk that matches the labeled ground truth.
- **Ground-truth source hit rate** — whether retrieval returned at least one
  labeled relevant source, reported separately from citation accuracy.
- **Refusal-marker rate** — whether the answer contains one of the configured refusal phrases. This is a phrase-based proxy, not a semantic judgment of whether the response truly abstained.

## Historical live retrieval benchmark baseline (legacy path)

Measured with:

```bash
HF_HUB_OFFLINE=1 .venv/bin/python -u -m backend.evaluation.benchmark --live
```

The historical run seeded a temporary organization through the legacy `process_document` / `DocumentChunk` path, indexed the corpus in PostgreSQL/Qdrant, evaluated all 60 questions, and removed the seeded data. It did not exercise the current generation-aware production retrieval path.

**Historical result: 16 documents / 220 chunks / 60 evaluation questions.**

| configuration | Recall@1 | Recall@5 | Recall@10 | Precision@10 | MRR |
|---|---:|---:|---:|---:|---:|
| BM25 | **0.6667** | 0.8667 | 0.9500 | 0.0950 | **0.7483** |
| Dense | 0.6333 | 0.8667 | **1.0000** | 0.1000 | 0.7334 |
| Hybrid RRF | 0.6333 | **0.9333** | **1.0000** | 0.1000 | 0.7481 |
| Hybrid + reranker | 0.6333 | **0.9333** | **1.0000** | 0.1000 | 0.7440 |
| Hybrid Full | 0.6333 | 0.8333 | 0.8500 | 0.0850 | 0.7056 |

### Honest interpretation

- The best **Recall@1 is 66.67%**, achieved by BM25. The 93.33% figure is
  **Recall@5**, not Recall@1 and not answer accuracy.
- Hybrid RRF reaches **93.33% Recall@5** and **100% Recall@10** on this dataset,
  meaning the relevant evidence is generally present in the retrieved set even
  when it is not ranked first.
- The cross-encoder reranker **did not improve** Recall@1, Recall@5, Recall@10,
  or MRR on this current benchmark. Its MRR (0.7440) is slightly below RRF
  (0.7481). The project therefore does not claim that reranking improved this
  benchmark.
- The results are a baseline for this benchmark, not a universal production
  accuracy claim. The dataset is still small relative to a real enterprise
  corpus.
- These measurements predate the 2026-12-19 chunker correction that preserves
  repeated source passages and advances page-offset matching to the next
  occurrence. Re-run the live benchmark after reindexing and refresh the chunk
  count and metrics before treating this as the current baseline.

## Historical legacy cleanup verification

The completed legacy-path run reported:

- leftover documents: **0**
- leftover chunks: **0**
- leftover organizations: **0**
- leftover users: **0**
- leftover Qdrant points: **0**

This verifies the legacy benchmark's temporary organization and indexed data were removed. The corrected generation-aware harness now additionally verifies generation chunks, generation rows, write intents, cleanup jobs, audit rows, storage, and Qdrant points.

## Historical results

Older 30-question / 10-document measurements are retained only as historical
engineering evidence. They must not be presented as the current benchmark.

The historical live result was:

- BM25 Recall@1 0.6333, MRR 0.9611
- Dense Recall@1 0.6333, MRR 0.9611
- Hybrid RRF Recall@1 0.6500, MRR 0.9778
- Hybrid + reranker Recall@1 0.6667, MRR 1.0000

Those numbers came from the earlier corpus and are intentionally separated from
the current 60-question evaluation.

## Chunk-overlap experiment

The chunk-overlap sweep keeps the chunk size fixed at the production default
(3,000 characters), uses the same labelled questions and source documents for
each run, and compares overlap values of 0, 150, 300, 400, and 600 characters.
It reports chunk count, Recall@1/5/10, Precision@10, nDCG@10, and MRR for BM25.

Run it with:

```bash
.venv/bin/python -m backend.evaluation.benchmark --overlap-sweep
```

A second command evaluates a separate holdout made from eight generated
synthetic DOCX documents and 40 independently worded questions. It runs the
actual DOCX extractor and production chunker for every overlap setting:

```bash
.venv/bin/python -m backend.evaluation.holdout_overlap_benchmark
```

The synthetic corpus is deliberately separate from the existing 16-document
benchmark corpus. It is useful for repeatable regression checks, but it is not
a substitute for evaluating newly supplied real-world customer documents.
Its metrics are BM25 retrieval metrics only; it does not measure dense search,
reranking, generation, citations, or semantic answer quality.

This is an offline lexical-retrieval experiment. It does not establish the
best overlap for dense retrieval, reranking, answer quality, citation support,
or unseen documents. Those require the generation-managed live evaluation and
a separately held-out document/question set. Do not select a production
configuration from this sweep alone.

## Reproducing

```bash
# Offline retrieval benchmark
.venv/bin/python -m backend.evaluation.benchmark

# Live retrieval benchmark
HF_HUB_OFFLINE=1 .venv/bin/python -u -m backend.evaluation.benchmark --live

# End-to-end answer benchmark (requires the local runtime stack)
.venv/bin/python -m backend.evaluation.answer_benchmark
```

The live retrieval benchmark requires PostgreSQL, Qdrant, and the local
embedding/reranker models. It creates a throwaway organization and cleans up
its seeded data afterward. Run it against a scratch database/environment rather
than production data.

## Limitations

- The current retrieval benchmark has 60 positive questions over 16 documents;
  it is still much smaller and cleaner than a real enterprise corpus.
- Retrieval metrics do not equal end-to-end answer quality.
- No human-rated helpfulness or fluency score is claimed by the retrieval
  benchmark.
- Local model latency is hardware-dependent and is not a production SLA.
- No claim is made that reranking improves retrieval unless a measured
  benchmark demonstrates it.


## Historical metric scope

The previously published live benchmark table was produced using the legacy `DocumentChunk` ingestion and retrieval path. It is retained for historical comparison only and must not be interpreted as a measurement of the current generation-aware production RAG path. The corrected harness has not yet been run against the local model/runtime stack, so no current production-path retrieval metrics are claimed. The corrected `--live` retrieval benchmark now ingests through `process_document_generation`, evaluates active-generation dense and BM25 retrieval, applies the same tenant-scoped query normalization as the RAG service, and runs the full hybrid path with `use_active_generations=True`. The end-to-end answer benchmark also uses active-generation chunks for its ground-truth corpus and calls the production `answer_question` service. Re-run it after reindexing before publishing current production retrieval metrics.


## Knowledge-base overview and multi-question coverage

Generation-managed ingestion now stores bounded extractive summaries and
frequency-based topic terms on each staging generation. The active-generation
pointer controls visibility. The paginated overview endpoint reports document
metadata without loading all chunks. Chat inventory questions use SQL metadata;
corpus/topic questions use active document summaries and document-level source
citations. Multi-question requests are conservatively decomposed into at most
four clauses and retrieve each clause through the existing hybrid path.

The current deterministic tests cover summary extraction, tenant-scoped
pagination, legacy first-chunk fallback, stale-generation visibility,
document inventory, topic-to-document discovery, and multi-part streaming.

The bounded 12-document generation context uses deterministic hash-priority
sampling across eligible document IDs rather than always selecting the earliest
records. Corpus topic frequencies are aggregated across the paginated scan.
This improves sample coverage but does not guarantee that every document's
content appears in the generated prose; the endpoint's paginated inventory
remains the complete metadata view.
These tests do not establish semantic topic quality, complete corpus-summary
coverage, answer completeness, or citation entailment.

**Not yet measured:** held-out overview completeness, topic identification
accuracy, per-subquestion completeness/refusal accuracy, citation entailment,
real-provider end-to-end latency, and memory/latency at increasing corpus sizes.
The existing retrieval overlap benchmarks do not measure these capabilities.
Do not treat their results as evidence of overview or multi-question quality.
