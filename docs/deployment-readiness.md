# Deployment Readiness

**Assessment date:** 2026-12-18  
**Scope:** current NEXORA codebase after final hardening, gap closure, evaluation
updates, and documentation cleanup.

## 1. Executive status

### Repository engineering baseline: VERIFIED

The application has a verified engineering baseline with automated tests,
PostgreSQL migrations, tenant-scoped authorization, retrieval evaluation,
security controls, document lifecycle recovery, and CI checks. The deployment
repository now includes a production Compose stack with Qdrant readiness gating,
loopback-only API publishing by default, and CI validation of Compose syntax.

### Public production deployment: NOT CLAIMED

NEXORA is intentionally documented as **production-oriented**, not as a fully
operational production SaaS. A real deployment would still require operational
infrastructure such as TLS/secrets management, backups and disaster recovery,
shared storage for multiple replicas, durable background jobs, centralized
observability, capacity testing, and production model serving.

That distinction is deliberate. The repository does not claim traffic,
availability, throughput, or scale that has not been measured.

## 2. Current verification evidence

### Automated test and CI baseline

The latest PR CI verification for the durable document-lifecycle and
deployment-readiness changes completed successfully:

- **706 tests passed**, with no failures, errors, or skips, in 142.99 seconds.
- GitHub Actions run [50326702331](https://github.com/Sujeet-Kona/NEXORA/actions/runs/50326702331)
  (run #543) tested PR #28's merge commit
  `30afdd01da59353f01356384f09dae267595d412`, which includes PR head
  `2dba7162341b7bef5be23215fe349deedc0bc103`.
- Run #543 built the production API image and booted the isolated production
  Compose stack. PostgreSQL and Qdrant became healthy, the API `/health`
  endpoint passed, and in-container Alembic reported
  `a4b5c6d7e8f9 (head)`.
- The run also passed Qdrant service readiness, production Compose
  configuration validation, PostgreSQL migrations, `pip-audit`
  (`No known vulnerabilities found`), backend byte-compilation, and the
  full pytest suite. The `pytest-results` artifact uploaded successfully.
- The PostgreSQL + real-Qdrant integration tests exercised generation
  upsert/query/delete/count operations, including the delayed-upsert lifecycle
  regression coverage.

Additional local integration verification on **2026-11-07** used PostgreSQL 17
and Qdrant 1.19.1 with the integration services running:

- **590 tests passed**
- **0 skipped**
- **0 warnings**
- Alembic migrations applied successfully to the isolated `nexora_test` database
- backend byte-compilation passed
- `pip-audit 2.10.1 -r requirements.txt`: **No known vulnerabilities found**

The local integration run is separate from the GitHub Actions baseline; the
two test counts are not being conflated. CI runs the test stack through GitHub
Actions. The live retrieval benchmark is not part of CI because it requires
heavyweight embedding/reranker models and Qdrant.

### Live retrieval evaluation

The current live benchmark uses the production document-processing path and
reports:

- 16 benchmark documents
- 220 processed chunks
- 60 evaluation questions
- BM25, dense retrieval, RRF, cross-encoder reranking, and full hybrid variants
- cleanup verification after the run

Current headline result:

| Configuration | Recall@1 | Recall@5 | Recall@10 | Precision@10 | MRR |
|---|---:|---:|---:|---:|---:|
| BM25 | **0.6667** | 0.8667 | 0.9500 | 0.0950 | **0.7483** |
| Dense | 0.6333 | 0.8667 | **1.0000** | 0.1000 | 0.7334 |
| Hybrid RRF | 0.6333 | **0.9333** | **1.0000** | 0.1000 | 0.7481 |
| Hybrid + reranker | 0.6333 | **0.9333** | **1.0000** | 0.1000 | 0.7440 |
| Hybrid Full | 0.6333 | 0.8333 | 0.8500 | 0.0850 | 0.7056 |

The reranker was evaluated honestly: on this corpus it did **not** improve the
aggregate retrieval metrics over RRF.

### Cleanup verification

The completed live benchmark reported zero leftovers for:

- benchmark documents
- benchmark chunks
- benchmark organizations
- benchmark users
- Qdrant points

This confirms that the temporary benchmark data was removed after evaluation.

## 3. Security readiness

Implemented controls include:

- Argon2 password hashing
- constant-time login verification using a dummy hash
- JWT expiry enforcement
- supported HMAC algorithm validation
- refresh-token hashing, rotation, and revocation
- JTI denylisting
- per-email login throttling
- upload size/content-type/magic-byte validation
- guarded local file storage
- tenant-scoped PostgreSQL and Qdrant access
- organization-level RBAC
- audit logging with an allowlisted detail set
- generic internal-error responses with request IDs
- production fail-fast configuration validation
- no tracked production secrets
- dependency security auditing in CI

### Operational caveats

These are known architecture boundaries rather than hidden defects:

- Login, upload, and per-user RAG throttling are process-local for the single
  API worker. The OpenRouter free-account guard is also process-local; OpenRouter
  enforces its own account quota. Multi-worker or multi-replica deployments need
  shared rate limiting rather than these in-memory guards.
- Uploaded files use local filesystem storage. Multi-replica deployments need
  shared persistent storage or object storage.
- Uploaded jobs are persisted as `PENDING` document rows and a bounded
  database-polling dispatcher recovers expired leases and redispatches them
  after process restart. Upload requests still use FastAPI `BackgroundTasks`
  for immediate execution; the database poller is the recovery path, not an
  external broker. Processing remains in the API process, so a separate worker
  service/queue is still a future scaling option.
- No universal production throughput or availability claim is made.

## 4. Reliability readiness

The document lifecycle includes explicit handling for:

- `PENDING → PROCESSING → READY`, failure, retry, and stale-processing recovery.
- PostgreSQL row-locking and attempt/lease ownership checks around document
  replacement, deletion, and generation writes.
- Durable Qdrant generation-write intents recorded before external upserts.
- Durable cleanup jobs for retired/abandoned generations, legacy vectors,
  superseded files, and document-deletion tombstones.
- Retryable cleanup with leases/backoff, organization/document/generation
  scoping, idempotent deletes, and protection for active generations.
- Startup and periodic reconciliation of pending cleanup work.

Normal retrieval exposes only chunks belonging to the active generation of a
`READY` document. Deletion commits a durable tombstone before physical cleanup;
Qdrant and file deletion can therefore remain pending and be retried without
making the deleted document available again.

PostgreSQL and Qdrant are not a distributed transaction. The write-intent
expiry uses the configured Qdrant request timeout plus a conservative grace
period. This is an operational bound, not a mathematical guarantee against an
arbitrarily delayed server-side write. The real-Qdrant delayed-upsert regression
test runs in CI, but production behavior still depends on the configured
timeouts, Qdrant availability, and reconciler execution.

## 5. Evaluation limitations

The live retrieval benchmark is an engineering baseline, not a production SLA.

- The corpus is controlled and small compared with a real enterprise corpus.
- Retrieval metrics are not answer-quality metrics.
- The 93.33% headline is **Recall@5**, not accuracy.
- No human-rated helpfulness or fluency score is claimed.
- Answer fact-match and refusal metrics are lexical phrase heuristics, not semantic or human review.
- Local model latency is hardware-dependent.
- The benchmark does not establish production throughput or concurrency.
- The cross-encoder is not claimed to improve retrieval unless a future measured
  benchmark demonstrates that improvement.

Historical answer-quality runs remain documented as historical evidence and are
not substituted for the current retrieval benchmark.

## 6. Deployment requirements for real traffic

Before using NEXORA for real external traffic, the deployment should provide:

1. `ENVIRONMENT=production` with a fresh strong `JWT_SECRET_KEY` supplied via an explicit production env file (never reuse the development `.env`).
2. Secure PostgreSQL credentials and backups with a tested restore procedure.
3. Persistent Qdrant storage and persistent document storage.
4. TLS termination at a host reverse proxy; production Compose binds the API to `127.0.0.1` by default. Configure explicit CORS origins.
5. Shared rate limiting if multiple API replicas are deployed.
6. Durable background-job infrastructure if ingestion volume requires it.
7. Centralized logs/metrics/tracing and alerting.
8. Load testing at expected concurrency and documented capacity limits.
9. Production-grade model serving or a managed LLM provider.
10. Secret management outside the repository.
11. Repeat the Docker image build and isolated Compose smoke test on the actual target host; CI proves the repository stack boots in a clean runner, not that the target host's networking, storage, model endpoint, or reverse proxy is configured correctly.

These are deployment requirements, not reasons to add unnecessary infrastructure
to the student project itself.

## 7. Final assessment

NEXORA should be presented as:

> **A production-oriented, multi-tenant RAG backend with tested security,
> lifecycle recovery, retrieval evaluation, and honest operational boundaries.**

It should **not** be presented as:

- a production SaaS serving real customers,
- a horizontally scaled distributed system,
- a measured high-throughput service,
- or a system with universally proven answer accuracy.

For the project portfolio and resume, the engineering baseline is complete.
Further work should only be added when it serves a specific learning or
production requirement.
