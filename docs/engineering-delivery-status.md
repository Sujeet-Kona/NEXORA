# NEXORA engineering delivery checkpoint

**Snapshot:** 2026-12-21  
**Working branch:** `feat/query-normalization`  
**Stack base:** `feat/frontend-production-integration`  
**Base SHA:** `c07f058ce533267cd575b4fd5b2bc7bfe016f8ad`  
**Reviewed application-code head:** `0ef78df11d141e6b47cc2bda5208f7b57cfdde84`  
**Latest documentation-only head:** `a8a9157fefc784d6d92db91230722e3b0b842352` (status refresh; latest follow-up docs CI is running).  
**Working PR:** [#31](https://github.com/Sujeet-Kona/NEXORA/pull/31), ready for review, open, unmerged  
**Latest application-code CI:** PASS on code head `0ef78df11d141e6b47cc2bda5208f7b57cfdde84`. GitHub Actions run [#813](https://github.com/Sujeet-Kona/NEXORA/actions/runs/50766412237) completed successfully: 831 tests passed in 154.36s; production Compose smoke, PostgreSQL migrations, `pip-audit`, byte-compilation, Ruff, offline retrieval benchmark, chunk-overlap sweep, unseen synthetic DOCX holdout benchmark, and ARM64 production image build passed. Documentation-only commits `6ea84a8` and `a8a9157` corrected stale readiness/PR status wording; follow-up CI run [#815](https://github.com/Sujeet-Kona/NEXORA/actions/runs/50768616958) is validating that latest documentation-only head. No live public deployment is claimed.

This is a working engineering checkpoint, not a production-readiness sign-off. Statuses below describe evidence inspected so far and must be refreshed as work continues.

## Delivery checklist

| Stage | Status | Evidence / remaining verification |
|---|---|---|
| 1. Repository discovery and baseline | PARTIAL | Inspected branch inventory, open PR stack, README, CI, frontend, RAG, retrieval, lifecycle, deployment docs, and selected services. A complete file-by-file audit is still in progress. |
| 2. Architecture and dependency map | PARTIAL | FastAPI modular monolith; PostgreSQL source of truth; Qdrant dense index; local file storage; BGE-M3; BM25; RRF; cross-encoder; configurable Ollama/OpenAI-compatible generation; same-origin vanilla JS frontend. Full route/service/repository dependency map remains to be completed. |
| 3. Security and data integrity | PARTIAL | Fixed active-key eviction in request throttling and added expiry for idle login-failure counters. Existing JWT, refresh rotation, RBAC, tenant-scoped SQL/Qdrant access, audit logging, upload validation, and delayed-write cleanup remain under review. Independent adversarial review, token-family reuse policy, and multi-worker rate limiting remain open. |
| 4. Backend and database | PARTIAL | Existing CI includes PostgreSQL migrations and tests. Full API contract, transaction, concurrency, pagination, and failure-path audit remains open. |
| 5. Document processing and Qdrant lifecycle | PARTIAL | Generation-aware attempt ownership, SQL write intents, tombstones, durable cleanup jobs, and reconciliation exist in the integration branch. PostgreSQL/Qdrant are not atomic; Qdrant write fencing is bounded by request timeout plus grace. The legacy processor has weaker ownership/fencing. Real target-host crash/recovery behavior is not verified. |
| 6. RAG and retrieval | PARTIAL | Added tenant-scoped typo correction, bounded vocabulary caching/invalidation, shared active-generation SQL chunk snapshots, and a signature-keyed active-generation BM25 cache. Supplied active chunks are tenant/document filtered in both dense and lexical retrieval. Reranker inference is serialized, score outputs are validated, and failures return a sanitized 503 rather than an unsafe fallback. Both live benchmark harnesses use generation-managed ingestion; historical metrics are labelled legacy and no fresh production-path metrics are claimed. Threshold calibration and current live re-evaluation remain open. |
| 7. Frontend/backend integration | PARTIAL | Same-origin UI supports authentication, workspace management, PDF/DOCX upload/replacement/deletion, status polling, streamed chat, and source-passage preview. Added stream cancellation and conversation/source reset on workspace switch or sign-out. Browser tests use mocked API responses; a complete journey against live PostgreSQL/Qdrant is not established. |
| 8. Blue UI/UX redesign | IN PROGRESS | Added a blue/white design system, refined auth/workspace/chat/library spacing and typography, improved muted-text contrast, and aligned browser theme color. Browser checks cover theme tokens and tablet/mobile overflow; visual review and full accessibility audit remain pending. |
| 9. Performance and resource management | PARTIAL | Added bounded tenant/document-scope vocabulary caching, shared active-generation chunk loading, a tenant/generation/chunk-signature BM25 index cache with size caps and lifecycle invalidation, fast cached embedding access after single initialization, and serialized cross-encoder inference. Active chunk text is still loaded from SQL per query; target-host resource profiling remains open. |
| 10. Automated tests and CI | PASS (application-code head; docs-only follow-up running) | Application-code head `0ef78df` passed run #813: 831 tests in 154.36s, production Compose smoke, migrations, `pip-audit`, byte-compilation, Ruff, offline retrieval benchmark, overlap/holdout sweeps, and ARM64 image build. |
| 11. Docker and deployment | PARTIAL | Exact-head CI run #783 passed production Compose API/frontend smoke, migrations, and ARM64 image build. No live OCI VM, DNS/TLS, target-host inference, or external provider quota test is claimed. |
| 12. Full end-to-end regression | NOT VERIFIED | Mocked browser tests exist. Real upload → process → query → citation → delete → restart/persistence journey against the complete deployed stack remains required. |
| 13. Final deployment readiness | NOT READY | External deployment and operational drills remain unverified; several code-level audits are incomplete. |

## Changes made on this working branch

- Added tenant-scoped query normalization before retrieval while preserving the original user question for answer generation.
- Added conservative adjacent-transposition and repeated-key correction paths.
- Added token-length candidate buckets so cached vocabulary correction avoids rebuilding/scanning the entire normalized vocabulary for every query.
- Added a bounded, tenant/document-scope vocabulary cache with a 30-second TTL and explicit organization invalidation.
- Added invalidation after legacy processing, generation activation, document version replacement, status changes, and deletion.
- Added tests for cache reuse, invalidation, tenant isolation, adjacent transposition, and repeated-key correction.
- Applied a blue/white enterprise design system with refined layout/typography, accessible supporting-text contrast, and tablet/mobile responsive rules.
- Added workspace-switch/sign-out cancellation for SSE requests and explicit OpenAI-compatible stream cleanup on disconnect.
- Added bounded request-throttle behavior, idle login-failure expiry, and single-instance embedding/reranker initialization.
- Shared one active-generation SQL chunk snapshot between dense and lexical retrieval for each hybrid request.
- Added bounded active-generation BM25 index caching keyed by tenant and exact document/generation/chunk IDs, with lifecycle invalidation and tenant filtering.
- Added serialized cross-encoder inference, score validation, and a sanitized 503 path for reranker initialization/inference failures.

## Known follow-up issues

1. Active-generation chunk text is still loaded from SQL per hybrid request. Dense and lexical retrievers share one snapshot, and the BM25 index is cached by the exact tenant/generation/chunk signature for bounded corpus sizes. A persistent SQL chunk-snapshot cache and target-corpus memory/latency profiling remain future performance tasks.
2. Query correction quality still needs a larger labeled typo set and evaluation of correction precision/recall, retrieval Recall@K/MRR, and refusal regressions.
3. The cross-encoder threshold is based on a sigmoid transform of ranking logits. It must not be treated as a calibrated relevance probability; threshold calibration and live evaluation are required before changing it.
4. The current UI has no verified live-stack browser run. The blue theme has automated tablet/mobile overflow and token checks, but still needs visual review, keyboard/screen-reader review, and a full accessibility audit.
5. Workspace switching and sign-out now abort the active frontend stream; the OpenAI-compatible provider stream is explicitly closed in `finally`. Full disconnect/cancellation behavior still needs an end-to-end run against a live provider.
6. Backup/restore scripts have static and mocked tests, but a real encrypted backup and isolated restore drill have not been completed.
7. No public deployment, real OCI provisioning, DNS/TLS, live provider quota, or target-host model performance is claimed.

## Git and safety

- PR #31 is ready for review and unmerged; base is the frontend integration branch.
- PRs #23, #28, #29, and #30 remain part of the existing dependency stack and must be reviewed in order.
- Never push directly to `main`, force-push, or merge without explicit approval.
- Preserve the user's local environment and data. Do not use destructive Compose volume operations against existing user data.
