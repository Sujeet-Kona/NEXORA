# Deployment Readiness

**Assessment date:** 2026-12-18
**Branch under review:** `feat/frontend-production-integration`  
**Scope:** current NEXORA codebase after final hardening, gap closure, evaluation
updates, and documentation cleanup.

## 1. Executive status

### Previously verified integration baseline: PASS

The integration baseline at PR #30 head `fd990ca02f9fe89efde8c479bec29bece0dfdc36`
passed the recorded 721-test CI run and production ARM64/Compose smoke checks.

### Current post-CI branch state: NOT YET VERIFIED

The branch has since received additional Compose, frontend upload-progress,
backup/restore, Caddy and regression-test changes. Those changes are present
in source, but the previous CI run does not cover them. The current branch must
not be called fully verified until the relevant tests and runtime drills pass.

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

The latest recorded PR CI verification **before the post-CI hardening commits** completed successfully:

- **721 tests passed** in 116.35 seconds, with no reported failures.
- GitHub Actions run [50356896607](https://github.com/Sujeet-Kona/NEXORA/actions/runs/50356896607)
  (run #594) tested PR #30 head
  `fd990ca02f9fe89efde8c479bec29bece0dfdc36`.
- The run built the production API image on a native ARM64 runner.
- The isolated production Compose stack booted successfully. PostgreSQL and
  Qdrant became ready; API liveness and dependency readiness passed; packaged
  frontend HTML, CSS, and JavaScript were served; and the Hugging Face model
  cache volume passed its write-permission check.
- PostgreSQL migrations, `pip-audit`, backend byte-compilation, Ruff lint,
  and the full pytest suite passed.
- The CI run verifies the repository's Compose stack in a clean GitHub-hosted
  environment. It does not verify a real OCI VM, DNS/TLS, external LLM quota,
  ARM64 model inference performance, backups/restores, or browser-driven
  end-to-end user journeys.

### Changes after the last verified CI run

The integration branch subsequently added project-scoped Compose containers, browser-visible upload progress, an encrypted backup script, an isolated restore script, a host Caddyfile, and static/shell-parse regression tests. These changes are present in the branch but are **not covered by run #594**. Do not treat the historical 721-test result as verification of the newer branch head until a new CI run completes. The backup/restore scripts have not been executed against a real Compose deployment, and no recovery drill is claimed.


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
2. Secure PostgreSQL credentials, create encrypted backups, copy them off-host, and complete an isolated restore drill. Repository scripts now exist; the restore procedure remains unverified until executed.
3. Persistent Qdrant storage and persistent document storage.
4. TLS termination at the host Caddy reverse proxy (template: `deploy/Caddyfile`); production Compose binds the API to `127.0.0.1` by default. Configure DNS, firewall and explicit CORS origins.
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
