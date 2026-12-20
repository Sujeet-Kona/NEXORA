# NEXORA

[![CI](https://github.com/Sujeet-Kona/NEXORA/actions/workflows/ci.yml/badge.svg)](https://github.com/Sujeet-Kona/NEXORA/actions/workflows/ci.yml)

**A multi-tenant retrieval-augmented generation platform** built as a FastAPI modular monolith. NEXORA ingests PDF and DOCX documents, retrieves evidence through lexical and dense search, and produces cited answers through a configurable LLM provider (local Ollama or an OpenAI-compatible external provider). If retrieval does not return sufficient evidence, the system refuses before generation.

> **Scope:** NEXORA is a portfolio-focused engineering project that demonstrates backend systems, multi-tenant data isolation, document-processing reliability, and retrieval-augmented generation. It is not presented as a deployed or fully managed SaaS product. The retrieval metrics below apply only to the documented 16-document benchmark corpus; they are not production SLAs or universal answer-accuracy claims.

## Run locally

### Prerequisites

- Python 3.12
- Docker with the Compose plugin
- Ollama running locally with enough memory for the configured model, **or** credentials for an OpenAI-compatible inference provider

### Setup

```bash
git clone https://github.com/Sujeet-Kona/NEXORA.git
cd NEXORA
cp .env.example .env
```

Edit `.env` before starting the API:
- Replace `JWT_SECRET_KEY` with a fresh random value. Generate one with `python -c "import secrets; print(secrets.token_urlsafe(48))"`.
- Keep the default local PostgreSQL and Qdrant URLs when using the bundled development services.
- The default LLM configuration expects Ollama at `http://localhost:11434` with `qwen3:8b`. Start Ollama and run `ollama pull qwen3:8b` before asking questions. Alternatively, configure `LLM_PROVIDER=openai`, `OPENAI_API_KEY`, and `OPENAI_MODEL`; set `OPENAI_BASE_URL` when using a compatible gateway.

Start the development databases (this Compose file starts PostgreSQL and Qdrant only):

```bash
docker compose up -d
```

Create the Python environment, install runtime and test dependencies, apply migrations, and start the API:

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements-dev.txt
alembic upgrade head
uvicorn backend.main:app --reload
```

Open **http://127.0.0.1:8000/** for the web workspace. The first document-processing run downloads the configured embedding and reranking models from Hugging Face, so allow time, disk space, and network access for those model files.

### Useful verification commands

```bash
# Full test suite
pytest -q

# Static checks
ruff check backend tests

# Deterministic offline retrieval benchmark (no PostgreSQL/Qdrant/model service)
python -m backend.evaluation.benchmark
```

For browser E2E tests, install the Playwright Chromium browser with `python -m playwright install chromium` before running the suite. CI runs the browser setup and full test suite.

Stop the local database services with `docker compose down`. This preserves their named volumes; do not add `-v` unless you intentionally want to delete the local database and vector-store data.

See [Configuration](docs/configuration.md) for the full environment-variable contract and [Evaluation](docs/evaluation.md) for benchmark modes and limitations.

## Capabilities

- PDF/DOCX ingestion and document versioning.
- BGE-M3 dense embeddings and BM25 lexical retrieval.
- Reciprocal Rank Fusion (RRF) and cross-encoder reranking.
- Relevance filtering, grounded citations, and SSE response streaming.
- Tenant-scoped authorization across application and retrieval data.
- Deterministic refusal when sufficient evidence is unavailable.
- Attempt-owned document processing with generation-scoped staging, active-generation retrieval, stale recovery, and SQL-guarded promotion.

## Architecture

NEXORA separates API handling, authentication, tenant authorization, document lifecycle, retrieval, generation, and evaluation.

~~~mermaid
flowchart LR
    CLIENT[Client] --> API[FastAPI]
    API --> AUTH[JWT / RBAC / tenant scope]
    AUTH --> INGEST[Document ingestion]
    AUTH --> QUERY[Question answering]
    INGEST --> PG[(PostgreSQL)]
    INGEST --> FILES[Local document storage]
    INGEST --> EMB[BGE-M3 embeddings]
    EMB --> QD[(Qdrant)]
    QUERY --> BM25[BM25 retrieval]
    QUERY --> DENSE[Dense retrieval]
    BM25 --> RRF[RRF fusion]
    DENSE --> RRF
    RRF --> RERANK[Cross-encoder reranking]
    RERANK --> GATE{Sufficient evidence?}
    GATE -->|No| REFUSE[Deterministic refusal]
    GATE -->|Yes| LLM[Configured LLM provider]
    LLM --> CITATIONS[Validated citations]
    CITATIONS --> SSE[SSE response]
~~~

### Component responsibilities

| Component | Responsibility |
|---|---|
| PostgreSQL | Authoritative users, organizations, documents, versions, chunks, lifecycle state, and audit records |
| Qdrant | Dense-vector index and retrieval candidates; not the source of truth |
| Local storage | Uploaded source documents |
| BGE-M3 | Query and document-chunk embeddings |
| BM25 | Lexical retrieval |
| Cross-encoder | Candidate relevance scoring and threshold filtering |
| Configured LLM provider | Ollama local inference or an OpenAI-compatible external provider after evidence checks |

The core retrieval orchestration, rank fusion, authorization, lifecycle handling, and evaluation are implemented in the repository's Python services. The project uses langchain-text-splitters for text splitting; LangChain/LangGraph are not the core orchestration layer.

## Request and retrieval flow

1. Validate the request and authenticate the caller.
2. Resolve the caller's organization and enforce role/tenant permissions.
3. Run BM25 and dense Qdrant retrieval within the tenant scope.
4. Fuse rankings with equal-weight RRF.
5. Rerank the candidate pool with cross-encoder/ms-marco-MiniLM-L-6-v2.
6. Remove candidates below the configured relevance threshold.
7. If no usable evidence remains, return a deterministic refusal without calling the LLM.
8. Otherwise generate from selected evidence, validate citation references, and stream the response through SSE.

### Document lifecycle and reliability

Documents move through PENDING, PROCESSING, READY, and FAILED states. The API background worker uses attempt tokens and leases, generation-scoped SQL chunks/Qdrant vectors, readiness-gated promotion, and SQL active-generation retrieval. Only attempts with an explicitly expired lease are automatically recovered; lease-less legacy PROCESSING rows are not reclaimed from timestamps and require explicit administrative recovery. Durable Qdrant write intents and cleanup jobs track abandoned or retired generations, and a startup plus periodic reconciler retries scoped, idempotent cleanup. PostgreSQL row locking protects processing claims and conflicting replacement/deletion operations. Tenant scope is enforced in PostgreSQL and Qdrant, and retrieved hits are hydrated from authoritative SQL state before text is exposed. The external index and SQL are not a distributed transaction; the write-intent expiry is bounded by the configured Qdrant request timeout plus a grace period, not by a guarantee against arbitrarily delayed server-side writes.

Security controls include short-lived JWT access tokens, refresh-token rotation and revocation, Argon2 password hashing, login throttling, upload size/type/signature validation, guarded local file storage, static error responses, request IDs, and allowlisted audit details. Access JWTs do not currently carry a `jti` and are not denylisted: after logout, an already-issued access token remains valid until its expiry (30 minutes by default).

**Consistency boundary:** PostgreSQL and Qdrant do not participate in a single distributed transaction. Legacy retrieval excludes chunks from documents that are not READY; generation retrieval intentionally may keep serving the previous active generation while a replacement is PROCESSING or FAILED. A process failure or delayed external write can still leave stale/orphan Qdrant state until reconciliation completes. Cleanup intents are durable and retryable, but cross-store consistency is eventual rather than a distributed atomic transaction.

## Live retrieval evaluation

The live benchmark seeds an isolated benchmark organization, runs the normal ingestion/indexing path, evaluates labeled questions, and removes the temporary benchmark data.

**Last measured baseline (before the repeated-passage preservation fix):** 16 documents · 220 chunks · 60 labeled retrieval questions. Re-run after reindexing before treating the chunk count or metrics as current.

| Configuration | Recall@1 | Recall@5 | Recall@10 | Precision@10 | MRR |
|---|---:|---:|---:|---:|---:|
| BM25 | **66.67%** | 86.67% | 95.00% | 9.50% | **0.7483** |
| Dense | 63.33% | 86.67% | **100.00%** | 10.00% | 0.7334 |
| Hybrid RRF | 63.33% | **93.33%** | **100.00%** | 10.00% | 0.7481 |
| Hybrid + reranker | 63.33% | **93.33%** | **100.00%** | 10.00% | 0.7440 |
| Hybrid Full | 63.33% | 83.33% | 85.00% | 8.50% | 0.7056 |

### Interpretation

- Best Recall@1 in this run: **66.67%** (BM25).
- Hybrid RRF achieved **93.33% Recall@5** and **100.00% Recall@10**.
- The reranker did **not** improve the reported aggregate benchmark: MRR was 0.7481 for RRF and 0.7440 after reranking.
- Recall and precision are retrieval metrics, not answer accuracy.
- These measurements predate the 2026-12-19 repeated-passage preservation correction. That correction can change chunk counts when the source corpus contains repeated passages; re-run the live benchmark after reindexing before presenting these figures as current.
- Results describe this small, controlled corpus only.

The completed run verified cleanup of all temporary benchmark entities:

~~~text
leftover documents      = 0
leftover chunks         = 0
leftover organizations  = 0
leftover users          = 0
leftover Qdrant points  = 0
~~~

See [Evaluation](docs/evaluation.md) for methodology, reproduction steps, limitations, and historical results.

## Web interface

NEXORA includes a same-origin web workspace at `/`. It supports account registration and sign-in, organization selection and creation, PDF/DOCX uploads, document status visibility, streamed RAG chat, and retrieved-source metadata. The client uses the versioned API and keeps access/refresh tokens in page memory; reloading the page requires signing in again.

The inference provider is deployment-configured. When OpenRouter or another external provider is selected, retrieved document passages are sent to that provider for answer generation. Use only public or synthetic demo documents unless the provider's data-handling terms are appropriate for the information being processed. The interface does not claim private/local inference when an external provider is configured.

## Technology

| Area | Stack |
|---|---|
| Language / API | Python, FastAPI, Starlette, Uvicorn |
| Validation / configuration | Pydantic v2, pydantic-settings |
| Database / migrations | PostgreSQL 17, SQLAlchemy 2.0, Alembic |
| Vector retrieval | Qdrant, BGE-M3 |
| Lexical retrieval | BM25 / rank-bm25 |
| Reranking | sentence-transformers cross-encoder |
| LLM inference | Ollama local runtime or configured OpenAI-compatible provider |
| Documents | PyMuPDF, python-docx |
| Testing / delivery | pytest, Docker, Docker Compose, GitHub Actions |

## Repository guide

- [Architecture](docs/architecture.md) — components, request paths, ingestion and query flows.
- [Engineering delivery status](docs/engineering-delivery-status.md) — current implementation checklist, verification evidence, and open risks.
- [Deployment readiness](docs/deployment-readiness.md) — CI evidence and external deployment limitations.
- [Security](docs/security.md) — authentication, tenant isolation, rate limiting, and known boundaries.
- [Evaluation](docs/evaluation.md) — benchmark protocol, metrics, results, and limitations.
- [Document processing lifecycle status](docs/document-processing-lifecycle-current-status.md) — implemented generation path, cleanup/deletion risks, and remaining correctness checklist.
- backend/api/ — HTTP endpoints and SSE entry points.
- backend/services/ — ingestion, retrieval, generation, and lifecycle logic.
- backend/repositories/ — persistence and tenant-scoped data access.
- backend/evaluation/ — benchmark datasets and runners.

## Explicit limitations

- OCR for scanned/image-only PDFs is not implemented.
- Image understanding is not implemented.
- Retrieval benchmark results do not establish answer correctness or production performance.
- The reranker has not shown an aggregate improvement in the reported benchmark.
- The application is not represented as a deployed, managed production SaaS service.
- Generation-scoped abandoned-artifact reconciliation and document-deletion cleanup are implemented with durable SQL cleanup jobs, tombstones, and a retrying reconciler. This is bounded eventual consistency across PostgreSQL, Qdrant, and local storage—not a distributed transaction. Document indexing itself still uses in-process FastAPI background tasks, and the legacy benchmark processor retains weaker lease/write-fencing guarantees.


These measurements are also from the legacy `DocumentChunk` retrieval path. The live benchmark has since been corrected to use generation-managed ingestion, active-generation dense/BM25 retrieval, and tenant-scoped query normalization. The table below is historical only; run the corrected `--live` benchmark before making claims about current production retrieval.
