# Deployment Readiness

**Assessment date:** 2026-12-21
**Branch under review:** `feat/query-normalization` (PR #31, ready for review)  
**PR base:** `feat/frontend-production-integration` at `c07f058ce533267cd575b4fd5b2bc7bfe016f8ad`  
**Reviewed application-code head:** `0ef78df11d141e6b47cc2bda5208f7b57cfdde84`  
**Latest documentation-only head:** `05f71a871f8f8255a48dbc7dec95bab92f5e6453`  
**Scope:** integration base plus retrieval, security, UI, evaluation-harness, and reliability changes on the unmerged feature branch.

## 1. Executive status

### Repository integration CI: CURRENT CODE HEAD PASS

PR #31 remains open and unmerged, stacked on PR #30. Application-code head `0ef78df11d141e6b47cc2bda5208f7b57cfdde84` passed GitHub Actions run [#50766412237](https://github.com/Sujeet-Kona/NEXORA/actions/runs/50766412237) (#813), triggered by a push to `feat/query-normalization`. The test job completed with **831 passed in 154.36 seconds**. Subsequent documentation-only commits updated the delivery status and PR description. The latest PR head `05f71a871f8f8255a48dbc7dec95bab92f5e6453` passed GitHub Actions run [#50768723506](https://github.com/Sujeet-Kona/NEXORA/actions/runs/50768723506) (#817), including **831 passed in 167.98 seconds**. The run also passed production Compose smoke checks, PostgreSQL migrations, `pip-audit`, backend byte-compilation, Ruff lint, offline retrieval benchmark, chunk-overlap sweep, unseen synthetic DOCX holdout overlap benchmark, and the native ARM64 production image build. Chromium installation and the Playwright-based frontend browser tests were included in the pytest run; those browser tests use mocked API responses and do not prove a live browser journey against the complete backend/database/vector stack. This is CI evidence for the exact code head above, not a public deployment or production-operations sign-off.

### Public production deployment: NOT CLAIMED

NEXORA is intentionally documented as **production-oriented**, not as a
deployed or fully managed production SaaS. A real deployment still requires
cloud infrastructure, DNS/TLS, production secrets, live-provider verification,
target-VM capacity testing, off-host backups, an isolated restore drill, and
operational monitoring.

### OCI Always Free target constraints (checked 2026-12-19)

The current Oracle Always Free A1 allowance is equivalent to **2 OCPUs / 12 GB
RAM** for one continuously running VM, not 4 OCPUs / 24 GB. Always Free also
includes 200 GB total block volume and 20 GB Object Storage (50,000 requests
per month). A1 compute and Always Free block volumes are home-region-bound;
the home region cannot be changed after tenancy creation. A1 capacity can be
temporarily unavailable.

The deployment target is therefore one A1 VM using the OpenRouter free route
for LLM generation. Local BGE-M3 and cross-encoder memory/latency must be
measured on the actual VM before sign-off. The external provider receives
retrieved passages; only public or synthetic demo documents should be used
unless its data-handling terms are suitable.

See the official [Always Free limits](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm)
and [home-region rules](https://docs.oracle.com/en-us/iaas/Content/Identity/Tasks/managingregions.htm).
No tenancy or VM has been provisioned for this deployment yet.

That distinction is deliberate. The repository does not claim traffic,
availability, throughput, recovery time, or scale that has not been measured.

## 2. Current verification evidence

### Automated test and CI verification

The base PR #30 integration run completed successfully:

- **769 tests passed** in 149.14 seconds, with no reported failures.
- GitHub Actions run [50629157414](https://github.com/Sujeet-Kona/NEXORA/actions/runs/50629157414) (#678)
  tested exact head `c07f058ce533267cd575b4fd5b2bc7bfe016f8ad`.
- The preceding backup recovery change at `797d40e99a57eecac37b6dcdd8b9e94696d38f43`
  also passed CI run [50507691264](https://github.com/Sujeet-Kona/NEXORA/actions/runs/50507691264).
- The production API image built successfully on a native ARM64 runner.
- The isolated production Compose stack booted successfully. PostgreSQL and
  Qdrant became ready; API liveness and dependency readiness passed; packaged
  frontend HTML, CSS, and JavaScript were served; and the Hugging Face model
  cache volume passed its write-permission check.
- PostgreSQL migrations, `pip-audit`, backend byte-compilation, Ruff lint,
  and the full pytest suite passed.
- The Playwright browser journey passed login, workspace creation, document
  upload, complete and interrupted answer streams, citation passage preview,
  mobile workspace navigation, accessible sign-out, and logout. The browser
  test intercepts API calls with mocked responses; it verifies frontend
  behavior, not a browser journey against the live FastAPI/PostgreSQL/Qdrant
  stack.
- The CI run verifies the repository's Compose stack in a clean GitHub-hosted
  environment. It does not verify a real OCI VM, DNS/TLS, external LLM quota,
  ARM64 model inference performance, off-host backups, or a completed restore
  drill.

### Remaining operational verification

The backup/restore scripts have not been executed against a real deployment. The backup script has shell-syntax/static contract checks and mocked success/failure-path tests in `tests/test_backup_prod.py`; these do not replace an actual encrypted backup and isolated restore drill.
No off-host backup, isolated restore drill, target-VM performance measurement,
public DNS/TLS check, or live OCI application journey is claimed. The corrected
generation-aware live retrieval and answer benchmarks have not yet been run;
the historical 220-chunk results remain legacy-path evidence only.


### Historical live retrieval evaluation baseline (legacy path)

The historical baseline was produced by the legacy `DocumentChunk` ingestion/retrieval path, not the current generation-managed production RAG path. It reported:

- 16 benchmark documents
- 220 processed chunks (pre repeated-passage preservation correction)
- 60 evaluation questions
- BM25, dense retrieval, RRF, cross-encoder reranking, and full hybrid variants
- cleanup verification after the run

Historical legacy-path headline result (not current production-path metrics):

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

The historical legacy-path benchmark reported zero leftovers for:

- benchmark documents
- benchmark chunks
- benchmark organizations
- benchmark users
- Qdrant points

This confirms that the temporary data was removed in that historical legacy-path run. The corrected generation-aware benchmark now uses durable document-cleanup tombstones, worker fencing, and scoped cleanup jobs, but its live cleanup has not yet been executed against the local model/runtime stack.

## 3. Security readiness

Implemented controls include:

- Argon2 password hashing
- constant-time login verification using a dummy hash
- JWT expiry enforcement
- supported HMAC algorithm validation
- refresh-token hashing, single-use rotation, and revocation
- concurrent PostgreSQL refresh-rotation regression coverage
- no access-token JTI denylist: logout revokes the refresh token, while an already-issued access token remains valid until its expiry (30 minutes by default)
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

Historical answer-quality runs remain documented as historical evidence. The corrected generation-aware answer benchmark has not yet been executed; it must not be substituted with the legacy retrieval figures.

## 6. Deployment requirements for real traffic

Before using NEXORA for real external traffic, the deployment should provide:

1. `ENVIRONMENT=production` with a fresh strong `JWT_SECRET_KEY` supplied via an explicit production env file (never reuse the development `.env`).
2. Secure PostgreSQL credentials, create encrypted backups, copy them to the Always Free Object Storage allowance (within its quota), and complete an isolated restore drill. Repository scripts now exist; the restore procedure remains unverified until executed.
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

**Current verdict: NOT READY FOR PUBLIC PRODUCTION DEPLOYMENT.** Application-code head `0ef78df11d141e6b47cc2bda5208f7b57cfdde84` has passed CI run #813 (831 tests, production Compose smoke, migrations, dependency audit, lint, offline retrieval checks, and ARM64 image build). The generation-aware live RAG benchmark, full live-stack browser/API journey, target-host resource testing, public DNS/TLS, off-host backup, and isolated restore drill remain unverified.

NEXORA should be presented as:

> **A production-oriented, multi-tenant RAG backend with tested security,
> lifecycle recovery, retrieval evaluation, and honest operational boundaries.**

It should **not** be presented as:

- a production SaaS serving real customers,
- a horizontally scaled distributed system,
- a measured high-throughput service,
- or a system with universally proven answer accuracy.

The repository is a substantial production-oriented engineering prototype, not a verified production service. PR #31 still requires live generation-aware retrieval evaluation, a live generation-aware retrieval/answer benchmark, full live-stack browser/API workflows, target-host resource testing, and an isolated backup/restore drill. Do not describe NEXORA as production-ready or as serving real customers until those checks are completed.
