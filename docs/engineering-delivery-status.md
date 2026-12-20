# NEXORA engineering delivery checkpoint

**Snapshot:** 2026-12-20  
**Working branch:** `feat/query-normalization`  
**Stack base:** `feat/frontend-production-integration`  
**Base SHA:** `c07f058ce533267cd575b4fd5b2bc7bfe016f8ad`  
**Head at checkpoint creation:** `55cb007f15d3e5e30701228cad5ef6c1ef9d3722`  
**Working PR:** [#31](https://github.com/Sujeet-Kona/NEXORA/pull/31), draft, open, unmerged  
**Latest exact-head CI at checkpoint:** run [#681](https://github.com/Sujeet-Kona/NEXORA/actions/runs/50653907075), in progress when recorded.

This is a working engineering checkpoint, not a production-readiness sign-off. Statuses below describe evidence inspected so far and must be refreshed as work continues.

## Delivery checklist

| Stage | Status | Evidence / remaining verification |
|---|---|---|
| 1. Repository discovery and baseline | PARTIAL | Inspected branch inventory, open PR stack, README, CI, frontend, RAG, retrieval, lifecycle, deployment docs, and selected services. A complete file-by-file audit is still in progress. |
| 2. Architecture and dependency map | PARTIAL | FastAPI modular monolith; PostgreSQL source of truth; Qdrant dense index; local file storage; BGE-M3; BM25; RRF; cross-encoder; configurable Ollama/OpenAI-compatible generation; same-origin vanilla JS frontend. Full route/service/repository dependency map remains to be completed. |
| 3. Security and data integrity | NOT VERIFIED | Existing code/docs describe JWT, refresh rotation, RBAC, tenant-scoped SQL/Qdrant access, audit logging, upload validation, and delayed-write cleanup. Independent adversarial review remains required. |
| 4. Backend and database | PARTIAL | Existing CI includes PostgreSQL migrations and tests. Full API contract, transaction, concurrency, pagination, and failure-path audit remains open. |
| 5. Document processing and Qdrant lifecycle | PARTIAL | Generation-aware attempt ownership, SQL write intents, tombstones, durable cleanup jobs, and reconciliation exist in the integration branch. PostgreSQL/Qdrant are not atomic; Qdrant write fencing is bounded by request timeout plus grace. The legacy processor has weaker ownership/fencing. Real target-host crash/recovery behavior is not verified. |
| 6. RAG and retrieval | PARTIAL | Dense + lexical retrieval, RRF, cross-encoder, SQL-authoritative hydration, deterministic empty-context refusal, citation-index filtering, and SSE exist. Historical 60-question/16-document retrieval metrics predate the chunker correction. The reranker did not improve the historical aggregate benchmark. Threshold calibration and current live re-evaluation remain open. |
| 7. Frontend/backend integration | PARTIAL | Same-origin UI supports authentication, workspace management, PDF/DOCX upload, status polling, document actions, streamed chat, and source-passage preview. Current browser tests use mocked API responses; a complete browser journey against live PostgreSQL/Qdrant is not established. |
| 8. Blue UI/UX redesign | IN PROGRESS | Added a restrained blue/white design-token override to the existing UI and aligned browser theme color. Visual, accessibility, and responsive verification remains pending. |
| 9. Performance and resource management | NOT VERIFIED | A per-tenant query-vocabulary cache was added with bounded LRU, TTL, scoped keys, and lifecycle invalidation. Active-generation lexical retrieval still loads all active chunks and rebuilds BM25 on each request; this is a separate performance concern. Target-host model/resource profiling is not done. |
| 10. Automated tests and CI | IN PROGRESS | Owner-reported local baseline before the latest changes: 768 passed, 7 skipped; Ruff passed. Latest PR #31 exact-head CI run #681 was in progress at this checkpoint. Do not attribute the earlier local count to the latest head. |
| 11. Docker and deployment | PARTIAL | CI workflow builds the production image, starts an isolated production Compose stack, checks PostgreSQL/Qdrant/API readiness, migrations, packaged frontend, and builds ARM64. No live OCI VM, DNS/TLS, target-host inference, or external provider quota test is claimed. |
| 12. Full end-to-end regression | NOT VERIFIED | Mocked browser tests exist. Real upload → process → query → citation → delete → restart/persistence journey against the complete deployed stack remains required. |
| 13. Final deployment readiness | NOT READY | External deployment and operational drills remain unverified; several code-level audits are incomplete. |

## Changes made on this working branch

- Added tenant-scoped query normalization before retrieval while preserving the original user question for answer generation.
- Added conservative adjacent-transposition and repeated-key correction paths.
- Added a bounded, tenant/document-scope vocabulary cache with a 30-second TTL and explicit organization invalidation.
- Added invalidation after legacy processing, generation activation, document version replacement, status changes, and deletion.
- Added tests for cache reuse, invalidation, tenant isolation, adjacent transposition, and repeated-key correction.
- Applied a blue/white enterprise color-token layer to the existing frontend without changing its JavaScript workflows.

## Known follow-up issues

1. The current active-generation lexical retriever still loads all active-generation chunk text and constructs a BM25 index on every request. This is independent of the query-normalizer cache and needs a measured, tenant-safe solution.
2. Query correction quality still needs a larger labeled typo set and evaluation of correction precision/recall, retrieval Recall@K/MRR, and refusal regressions.
3. The cross-encoder threshold is based on a sigmoid transform of ranking logits. It must not be treated as a calibrated relevance probability; threshold calibration and live evaluation are required before changing it.
4. The current UI has no verified live-stack browser run, and the new blue theme has not yet passed visual/accessibility checks at desktop, tablet, and mobile breakpoints.
5. The current frontend stream has no user-facing cancellation control; client-disconnect/cancellation behavior needs an end-to-end audit.
6. Backup/restore scripts have static and mocked tests, but a real encrypted backup and isolated restore drill have not been completed.
7. No public deployment, real OCI provisioning, DNS/TLS, live provider quota, or target-host model performance is claimed.

## Git and safety

- PR #31 is draft and unmerged; base is the frontend integration branch.
- PRs #23, #28, #29, and #30 remain part of the existing dependency stack and must be reviewed in order.
- Never push directly to `main`, force-push, or merge without explicit approval.
- Preserve the user's local environment and data. Do not use destructive Compose volume operations against existing user data.
