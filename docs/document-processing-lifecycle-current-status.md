# NEXORA document-processing lifecycle: current status

**Reviewed:** 2026-12-01  
**PR:** [#23](https://github.com/Sujeet-Kona/NEXORA/pull/23)  
**Branch:** `feat/document-processing-attempt-ownership`  
**Source head at review:** `fdadaf66b888a18aab8bbb31f928577d7741ffbc`

This is the current-status reference for the generation-based document lifecycle. Older checkpoints in `document-processing-attempt-generation-design.md` are historical; verify them against current source before relying on them.

## Implemented path (source review)

- The API background worker routes processing through `process_document_generation`, not the legacy `process_document` pipeline.
- A pending document is claimed with an attempt token and expiring lease. Guarded SQL writes, lease renewal, failure finalization, and promotion require current ownership.
- Each attempt stages generation-specific SQL chunks and Qdrant vectors. Point IDs are generation-scoped; staging does not intentionally delete the previous active index.
- Readiness checks the staged SQL chunk indexes against generation-scoped Qdrant vectors. Promotion is conditional on current ownership and updates the active generation and READY state in SQL.
- Dense and lexical retrieval use the SQL active-generation pointer. Dense results hydrate from active SQL chunks; returned text and tenant scope are authoritative in SQL. Dense hits are checked for generation, tenant/document scope, non-boolean non-negative chunk index, and deterministic UUID5 point ID before hydration.
- Stale recovery resets expired PROCESSING documents to PENDING, clears attempt token/lease, and marks that attempt's staging rows abandoned. It does not delete vectors.
- Failed candidates can be retired without changing the active pointer.
- The legacy processor uses an atomic PENDING claim and refuses documents with active-generation pointers, generation history, or attempt/lease metadata. Its guard and regression test are verified by Run #403. Legacy processing still lacks an attempt lease and external-write fence.

## Lifecycle checklist

| Area | Status | Evidence / limitation |
|---|---|---|
| Attempt claim / lease | Implemented | Conditional claim; token-guarded renew/finalize |
| Generation-isolated staging | Implemented | SQL chunks and Qdrant IDs scoped by generation |
| Active-generation retrieval | Implemented | Dense and lexical SQL active-pointer filtering |
| Promotion readiness | Implemented | SQL chunk indexes checked against Qdrant generation indexes before promotion |
| Dense hit identity validation | CI verified | Run #401 on `bcc175d0`, 687 passed / 2 skipped; payload scope, chunk index and point identity validated before hydration |
| Stale attempt recovery | Implemented, external-write limitation remains | SQL recovery cannot cancel already-issued Qdrant requests |
| Legacy processor claim guard | CI verified | Run #403 on `a4289fa9`, 688 passed / 2 skipped |
| Failed candidate cleanup | Primitive only | Delete/count helper can race delayed writes; not automated |
| Abandoned-generation reconciler | **Missing** | No durable claim, retry, or terminal cleanup workflow |
| Late Qdrant write fence | **Missing / unproven** | Lease preflight does not cancel an already-in-flight request |
| Durable deletion intent / retry | **Missing** | External Qdrant, SQL, and local-file operations are not coordinated by persisted workflow intent |
| Legacy processor | **Still present** | Benchmark/evaluation callsites; no lease or external-write fence |
| Legacy stale-recovery overlap | **Confirmed risk** | Legacy claim has no attempt/lease; generic recovery can reclaim lease-less PROCESSING by stale `updated_at` after 30 minutes, while legacy indexing has no heartbeat |
| Cross-store atomicity | **Unavailable** | PostgreSQL and Qdrant do not share a transaction |
| Durable work queue | **Missing** | Processing is an in-process FastAPI background task |

## Confirmed lifecycle hazards

1. **Generation cleanup race:** deleting generation vectors and observing zero is not final if an earlier upsert can complete afterward. The helper is not a safe reconciler and remains unwired.
2. **Document deletion partial failure:** Qdrant purge precedes SQL deletion. SQL failure can leave a document without vectors; local-file failure after SQL deletion can leave an orphan file. No durable intent/retry record coordinates these operations.
3. **Late write after deletion:** an already-issued request can complete after the purge. SQL hydration prevents deleted SQL content from being returned, but orphan vectors can remain.
4. **Lease boundary:** SQL tokens/leases fence guarded SQL transitions, not an external request that already passed a preflight check.
5. **Legacy stale-recovery overlap:** the legacy processor claims PROCESSING without an attempt token/lease, and its indexing loop does not heartbeat. Recovery treats lease-less PROCESSING with stale `updated_at` as reclaimable after 30 minutes; a sufficiently long legacy indexing run could therefore continue after recovery resets the row, overlapping a new claim. This path remains limited to benchmark/evaluation callsites but is not fully fenced.

Do not enable automatic cleanup or claim deletion is reconciled until deterministic delayed-write tests and an external-write/deletion fencing protocol establish the guarantee.

## Next engineering order

- [x] Add a focused active-generation deletion regression test using an in-memory Qdrant instance; verify generation vectors and SQL generation rows are removed while a second tenant's generation vector remains.
- [ ] Reproduce late-write-after-cleanup and late-write-after-delete with controllable upsert barriers.
- [ ] Specify and validate external-write/deletion fencing; handle timeout and accepted-but-unacknowledged operations explicitly.
- [ ] Implement durable deletion intent/tombstone and retry checkpoints only after the fence and visibility contract are defined. Cover detail/list, retrieval, processing claims, and replacement.
- [ ] Add durable abandoned-generation cleanup claims/reconciler with idempotent cleanup and explicit terminal/tombstone policy; prove it cannot race late writes.
- [ ] Resolve the legacy stale-recovery overlap with a bounded lease/heartbeat and ownership-guarded writes, or disable stale reclaim for legacy work while defining a recovery policy; audit legacy callsites, document-wide operations, local storage cleanup, and migration downgrade/upgrade paths.
- [ ] Add concurrency/failure tests; run full CI on the exact final SHA; review all code, migrations, and docs before completion.

## Engineering changes
- `8f62c488f9d4a9658d7d502ba77de1a1cfac1b1c` — fix active-generation deletion regression setup: explicitly enable SQLite foreign-key cascades in the test before asserting SQL generation rows are removed.
- `c510b42c024e69988858d8be310a289dae8ead6e` — correct `docs/document-ingestion.md` to describe the generation-based API worker, legacy benchmark processor, active-generation version replacement behavior, and cleanup limitations.
- `fdadaf66b888a18aab8bbb31f928577d7741ffbc` — flush the generation parent in the deletion-test fixture before inserting its chunk; SQLite FK enforcement exposed the missing fixture flush.

- `16391b948ec353e8497d4eab4f79bf6b9967f414` — atomic legacy claim and refusal for generation-managed documents.
- `a4289fa9d4e2991811004146c6474c77f33130fd` — regression test for abandoned-generation document entering legacy processor.
- `e967f83d547808732d28417b4f8c044aeee18c06` — retrieval-integrity regression.
- `bcc175d02d9202e584aae197fbbd768f1648899a` — dense retrieval identity/scope validation and tests.
- `987c6b36354e1ce753259d7aad46d01d02c5d8e6` — lifecycle status/docs checkpoint.
- `b5b560e5accc9a54b92caf36815895fda817a7e1` — regression test for document deletion purging active-generation vectors and SQL generation rows without touching another tenant's vectors; CI pending at this checkpoint.

## CI verification
- Run [#410](https://github.com/Sujeet-Kona/NEXORA/actions/runs/46272860381) and [#411](https://github.com/Sujeet-Kona/NEXORA/actions/runs/46272880609) failed (688 passed, 2 skipped, 1 failed each) on the same active-generation deletion SQL-cascade assertion.
- Run [#413](https://github.com/Sujeet-Kona/NEXORA/actions/runs/46665392036) failed for test commit `8f62c488f9d4a9658d7d502ba77de1a1cfac1b1c`: enabling SQLite FK enforcement exposed that the fixture inserted the child chunk before the generation parent was flushed.
- Run [#414](https://github.com/Sujeet-Kona/NEXORA/actions/runs/46665452428) failed on the same child-before-parent fixture insertion.
- Run [#415](https://github.com/Sujeet-Kona/NEXORA/actions/runs/46666084292) failed on the same fixture insertion.
- Run [#416](https://github.com/Sujeet-Kona/NEXORA/actions/runs/46666637037) is in progress for ingestion documentation commit `c510b42c024e69988858d8be310a289dae8ead6e`.
- Run [#417](https://github.com/Sujeet-Kona/NEXORA/actions/runs/46666750980) is in progress for the parent-generation flush test fix `fdadaf66b888a18aab8bbb31f928577d7741ffbc`.
- Run [#418](https://github.com/Sujeet-Kona/NEXORA/actions/runs/46667115002) is in progress for code/test fix commit `fdadaf66b888a18aab8bbb31f928577d7741ffbc`.
- Run [#419](https://github.com/Sujeet-Kona/NEXORA/actions/runs/46667283482) is in progress for lifecycle status checkpoint `9d9a60cc884d30ec508d743f277680e40dee835b`.
- Run [#420](https://github.com/Sujeet-Kona/NEXORA/actions/runs/46667309097) is in progress for the latest PR head `df5bd90eb3e0df834c62e218d69b387da6973cb1` (CI link correction).

- Run [#416](https://github.com/Sujeet-Kona/NEXORA/actions/runs/46666190214) is in progress for ingestion-doc checkpoint `c510b42c024e69988858d8be310a289dae8ead6e`; exact run ID was observed at creation.
- Run [#412](https://github.com/Sujeet-Kona/NEXORA/actions/runs/46273050424) failed for `d94f7e73`: 688 passed, 2 skipped, 1 failed. The failure was the new deletion regression asserting SQL generation-row cascade while the shared SQLite test engine had foreign-key enforcement disabled. The test now enables and asserts `PRAGMA foreign_keys=ON` for that scenario; fix commit `8f62c488` awaits exact-SHA CI.

- Run [#399](https://github.com/Sujeet-Kona/NEXORA/actions/runs/46016882587) passed for `e967f83d`: 685 passed, 2 skipped, 5 warnings.
- Run [#401](https://github.com/Sujeet-Kona/NEXORA/actions/runs/46017324303) passed for `bcc175d0`: 687 passed, 2 skipped, 5 warnings.
- Run [#403](https://github.com/Sujeet-Kona/NEXORA/actions/runs/46152993501) passed for `a4289fa9`: 688 passed, 2 skipped, 5 warnings.
- Run [#408](https://github.com/Sujeet-Kona/NEXORA/actions/runs/46153463779) **passed for the latest reviewed branch head** `987c6b36354e1ce753259d7aad46d01d02c5d8e6`: 688 passed, 2 skipped, 5 warnings in 110.63 seconds. PostgreSQL 17 migrations, dependency audit (no known vulnerabilities), and backend byte-compilation completed successfully.

CI results are exact-SHA evidence, not local test execution or proof of lifecycle concurrency safety. No local tests were run for this review. The active-generation deletion regression test was added after Run #408 and awaits its own exact-SHA CI result. NEXORA is not represented as production-ready.
