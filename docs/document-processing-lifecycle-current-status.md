# NEXORA document-processing lifecycle: current status

**Reviewed:** 2026-12-18  
**Current implementation PR:** [#28](https://github.com/Sujeet-Kona/NEXORA/pull/28)  
**Working branch:** `fix/durable-document-lifecycle`  
**Base:** `feat/document-processing-attempt-ownership` at `929c62a0a088fb95872a9209c136aaca2bec4b9d`  
**Validation:** PR #28 remains draft. CI run #536 passed 706 tests with PostgreSQL and Qdrant; it tested application code at `30e11fba494da93694d7ca86080f6fffce04081c`. The current head contains documentation-only changes after that tested revision. No local test run is claimed.

This is the current-status reference for the generation-based document lifecycle. Older checkpoints in `document-processing-attempt-generation-design.md` are historical; verify them against current source before relying on them.

 > **2026-12-19 verification update:** PR #28 adds durable generation write intents, deletion tombstones that survive SQL cascades, retryable cleanup jobs, a periodic reconciler, and a real-Qdrant delayed-upsert regression. The full PR #30 integration head `b4d53a7991f6897b072a199ef73257ddd891e23d` passed CI run [#50501784944](https://github.com/Sujeet-Kona/NEXORA/actions/runs/50501784944): 726 tests, PostgreSQL migrations, Qdrant-backed tests, production Compose smoke, `pip-audit`, Ruff, byte-compilation, Playwright browser E2E, and the native ARM64 image build. This verifies the current repository test/build pipeline, not arbitrary delayed writes beyond the configured Qdrant request-timeout plus grace contract, nor live OCI behavior. The historical checkpoints below record earlier findings and must not be read as the current implementation status.

## PR #28 implementation under validation

- Each generation-scoped Qdrant upsert now requires a committed SQL write-intent row created while the document lease and staging-generation ownership are current.
- Qdrant requests use an explicit client timeout. The intent expiry includes a separate grace period; uncertain outcomes remain cleanup blockers until that expiry.
- Document deletion writes a durable cleanup tombstone containing document/tenant scope, generation IDs, and storage key in the same transaction as SQL document deletion. The tombstone has no FK and is retained after completion.
- The tombstone blocks later write-intent admission. Cleanup waits for active/uncertain intents, then deletes generation-scoped vectors, verifies zero remaining vectors, removes document-wide legacy vectors and local storage, and retries failures with backoff.
- Version replacement now commits legacy-vector and superseded-file cleanup jobs together with the new document metadata. Legacy vector cleanup is count-verified; a Qdrant/filesystem outage no longer rolls back a committed replacement or loses its cleanup scope.
- A periodic in-process reconciler claims due SQL cleanup jobs and discovers retired, failed, and abandoned generations. The cleanup intent itself is durable across process restarts; indexing still uses FastAPI background tasks.
- Failed-generation cleanup now enqueues durable work rather than performing a one-shot Qdrant delete/count from the repository helper.
- The real-Qdrant barrier test pauses an upsert before the Qdrant client call, performs logical deletion, releases the write, and verifies that reconciliation removes the late vector.

**Important guarantee boundary:** this is a bounded in-flight protocol based on the configured Qdrant client timeout plus grace period, not a distributed transaction. Its correctness depends on the deployed client/server/network respecting that operational bound. Exact-head integration CI and failure-injection tests must pass before this is treated as complete.


## Implemented path (source review)

- The API background worker routes processing through `process_document_generation`, not the legacy `process_document` pipeline.
- A pending document is claimed with an attempt token and expiring lease. Guarded SQL writes, lease renewal, failure finalization, and promotion require current ownership.
- Each attempt stages generation-specific SQL chunks and Qdrant vectors. Point IDs are generation-scoped; staging does not intentionally delete the previous active index.
- Readiness checks the staged SQL chunk indexes against generation-scoped Qdrant vectors. Promotion is conditional on current ownership and updates the active generation and READY state in SQL.
- Dense and lexical retrieval use the SQL active-generation pointer. Dense results hydrate from active SQL chunks; returned text and tenant scope are authoritative in SQL. Dense hits are checked for generation, tenant/document scope, non-boolean non-negative chunk index, and deterministic UUID5 point ID before hydration.
- Stale recovery resets only PROCESSING documents with a non-null expired lease, clears attempt token/lease, and marks that attempt's staging rows abandoned. Lease-less rows are not reclaimed from updated_at because the legacy indexer has no recurring lease heartbeat; those rows require explicit administrative recovery. Recovery does not delete vectors.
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
| Failed candidate cleanup | Durable job | Repository helper enqueues work; reconciler performs scoped delete/count and retries |
| Abandoned-generation reconciler | Implemented; CI verified | Durable SQL jobs, leases, retry backoff, startup/periodic polling; CI #536 passed |
| Late Qdrant write fence | Bounded write-intent protocol; CI verified | Intent admission is SQL-fenced; cleanup waits through request timeout plus grace; not a distributed transaction |
| Durable deletion intent / retry | Implemented; CI verified | Tombstone survives document/generation cascades; vector and file cleanup is retryable |
| Legacy processor | **Still present** | Benchmark/evaluation callsites; no lease or external-write fence |
| Legacy stale-recovery overlap | **Mitigated for automatic recovery** | Recovery now ignores lease-less PROCESSING rows; these require explicit administrative recovery. Legacy external writes still lack a fence |
| Cross-store atomicity | **Unavailable** | PostgreSQL and Qdrant do not share a transaction |
| Durable work queue | Partial | Cleanup jobs are durable SQL work items; document indexing remains an in-process FastAPI background task |

## Remaining lifecycle limitations and risks

1. **Bounded, not absolute, external-write fence:** the durable intent prevents cleanup from racing writes within the configured request-timeout-plus-grace window. It cannot mathematically exclude an arbitrarily delayed server-side write beyond that bound. Validate these settings against the deployed Qdrant/network behavior.
2. **Legacy processor:** it remains present for benchmark/evaluation callsites and does not have the generation worker's lease or external-write fence. Automatic stale recovery intentionally does not reclaim lease-less legacy PROCESSING rows; an administrator must recover a crashed legacy job.
3. **Indexing queue durability:** cleanup jobs are durable SQL work items, but document indexing still uses in-process FastAPI background tasks.
4. **Cross-store transactions:** PostgreSQL, Qdrant, and local filesystem storage do not share an atomic transaction. The tombstone/job protocol makes cleanup retryable; it does not create distributed atomic commit.
5. **Operational visibility:** metrics/alerts for pending cleanup age, expired write intents, retry counts, and reconciler failures are not yet implemented.

The real-Qdrant delayed-upsert regression and the PostgreSQL/Qdrant CI suite passed in run #536. This is meaningful integration evidence, not a universal proof of distributed correctness or a production deployment smoke test.

## Next engineering order

- [x] Add durable generation write-intent records and deletion tombstones in PR #28.
- [x] Add retryable cleanup jobs for document deletion and inactive retired/failed/abandoned generations.
- [x] Add controllable real-Qdrant delayed-upsert regression and unit tests for uncertain writes, retries, active-generation protection, and tombstone admission.
- [x] Pass PostgreSQL/Qdrant CI, migrations, dependency audit, byte-compilation, and 706-test suite in run #536.
- [ ] Validate timeout-plus-grace behavior under Qdrant restart, network timeout, process death, and multi-worker cleanup contention.
- [ ] Add metrics/alerts for pending cleanup jobs, expired write intents, retry counts, and cleanup age.
- [x] Disable timestamp-based stale reclaim for lease-less legacy PROCESSING rows; require explicit administrative recovery to avoid overlapping a live legacy indexer.
- [ ] Add a lease/heartbeat and ownership-guarded external writes to the legacy path, or remove its remaining callsites.
- [ ] Run a real production-image build and isolated production Compose smoke test on a Docker-capable host.
- [ ] Review migration downgrade/upgrade paths and file-storage backend support before marking production-ready.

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
- `8bed023b7bd5ddad3a368c6f652e7cd3b843566e` — restrict stale recovery to explicit expired leases; lease-less legacy rows are no longer reclaimed by timestamp.
- `9a0b83f781bec06c6e298574d3f085bac043c685` — add regression tests proving lease-less legacy and malformed token-without-lease rows remain PROCESSING rather than being reclaimed by timestamp.

## 2026-12-10 exact-head checkpoint

- PR #23 remains open and draft, unmerged. Its head is `7b268012db6f09f0b903921ef4bac61202039e2b`.
- Exact-head GitHub Actions run [#456](https://github.com/Sujeet-Kona/NEXORA/actions/runs/48340133665) completed successfully. The `test` job completed PostgreSQL container initialization, dependency installation, Alembic migrations, `pip-audit`, backend byte-compilation, pytest, and artifact upload. Pytest reported **690 passed, 2 skipped, 5 warnings** in 123.09 seconds. Two tests remain skipped; this run does not replace the separate real-Qdrant CI coverage tracked in draft PR #24.
- The warnings include Qdrant server-version compatibility lookup and two test uses of deprecated `datetime.utcnow()`; they did not fail the job.
- Source review reconfirmed that Qdrant generation upserts are not fenced against an ownership change after request submission. No cleanup reconciler or durable deletion-intent workflow was enabled. The distributed-write limitation remains open.
- No local tests were run.

## CI verification

- Runs [#410](https://github.com/Sujeet-Kona/NEXORA/actions/runs/46272860381)–[#412](https://github.com/Sujeet-Kona/NEXORA/actions/runs/46273050424) failed (688 passed, 2 skipped, 1 failed each): the test expected SQL cascade deletion while SQLite foreign-key enforcement was disabled.
- Runs [#413](https://github.com/Sujeet-Kona/NEXORA/actions/runs/46665392036)–[#417](https://github.com/Sujeet-Kona/NEXORA/actions/runs/46666750980) failed (688 passed, 2 skipped, 1 failed each): enabling FK enforcement exposed a fixture insertion-order issue (child generation chunk before parent generation). The test fixture now explicitly flushes the parent before inserting the child.
- Run [#418](https://github.com/Sujeet-Kona/NEXORA/actions/runs/46667115002) passed on exact code/test SHA `fdadaf66b888a18aab8bbb31f928577d7741ffbc`: 689 passed, 2 skipped, 5 warnings in 125.20 seconds.
- Run [#419](https://github.com/Sujeet-Kona/NEXORA/actions/runs/46667283482) passed on exact status-document SHA `9d9a60cc884d30ec508d743f277680e40dee835b`: 689 passed, 2 skipped, 5 warnings in 108.74 seconds. Dependency audit found no known vulnerabilities; byte-compilation and migrations completed.
- Run [#420](https://github.com/Sujeet-Kona/NEXORA/actions/runs/46667309097) passed (689 passed, 2 skipped, 5 warnings in 110.19s) for the CI-link docs commit; [#421](https://github.com/Sujeet-Kona/NEXORA/actions/runs/46667556769) passed (689 passed, 2 skipped, 5 warnings in 115.56s) for the status-doc commit. Both completed migrations, dependency audit (no known vulnerabilities), byte-compilation, and tests.
- Run [#424](https://github.com/Sujeet-Kona/NEXORA/actions/runs/46668676843) passed on exact docs SHA `cdddd17ad0055698992e7e1e6005aa41bc1549b6`: 689 passed, 2 skipped, 5 warnings in 121.88 seconds; PostgreSQL migrations, dependency audit, and byte-compilation completed.
- Run [#425](https://github.com/Sujeet-Kona/NEXORA/actions/runs/46899277681) passed on exact code/test SHA `9a0b83f781bec06c6e298574d3f085bac043c685`: 690 passed, 2 skipped, 5 warnings in 130.09 seconds; migrations, dependency audit, and byte-compilation completed.
- Run [#428](https://github.com/Sujeet-Kona/NEXORA/actions/runs/46899436759) passed on exact PR-head SHA `efe4b22e3ba080b0408c92db3fcb75a849e5b3fd`: 690 passed, 2 skipped, 5 warnings in 120.16 seconds; migrations, dependency audit, and byte-compilation completed.
- Earlier passes: [#399](https://github.com/Sujeet-Kona/NEXORA/actions/runs/46016882587) (685 passed), [#401](https://github.com/Sujeet-Kona/NEXORA/actions/runs/46017324303) (687 passed), [#403](https://github.com/Sujeet-Kona/NEXORA/actions/runs/46152993501) (688 passed), [#408](https://github.com/Sujeet-Kona/NEXORA/actions/runs/46153463779) (688 passed), and [#409](https://github.com/Sujeet-Kona/NEXORA/actions/runs/46272630081) (688 passed), each with 2 skipped and 5 warnings.
- No local tests were run. CI #425 validates the lease-less recovery code/tests, #428 validates a preceding PR head, #430 validates the 2026-12-05 head, and #432 validates the 2026-12-05 documentation head. Exact-SHA CI passing does not prove distributed lifecycle concurrency safety. NEXORA is not represented as production-ready.


## 2026-12-04 follow-up source review

- Rechecked the current PR metadata and source for document replacement/deletion, lease recovery, generation promotion, and abandoned-generation cleanup. PR #23 remains open and draft; current head is `def0d6b8ec87f6474fe7c55dbcdf739ebb077936`.
- Confirmed document replacement intentionally preserves the previous active generation while the replacement is processed; it removes only legacy document-wide vectors/chunks before switching the stored file and status back to PENDING. Do not purge active-generation vectors during replacement.
- Confirmed document deletion still performs Qdrant purge before SQL deletion/commit, then local-file deletion after SQL commit. This has partial-failure windows and no durable deletion intent. A delayed accepted Qdrant upsert can still recreate vectors after purge. No safe code-only patch was made because the repository has no verified external-write fencing/visibility contract or deterministic PostgreSQL+Qdrant concurrency harness.
- Confirmed cleanup of failed generations remains an unsafe primitive for unattended use: a successful delete and zero-count observation cannot exclude a late in-flight upsert. The discovery function is not a durable claim/retry reconciler.
- Run [#429](https://github.com/Sujeet-Kona/NEXORA/actions/runs/46900415838) completed successfully on exact PR head `def0d6b8ec87f6474fe7c55dbcdf739ebb077936`: 690 passed, 2 skipped, 5 warnings. PostgreSQL migration step, dependency audit, byte-compilation, and pytest all succeeded. This is CI evidence, not proof of distributed lifecycle correctness.
- No application-code changes were made in this follow-up: the remaining cross-store races cannot be safely repaired or validated through the available GitHub file-edit/CI path alone. Next required capability is a deterministic integration harness with controllable Qdrant upsert barriers and a disposable PostgreSQL/Qdrant pair, followed by a designed fencing/tombstone protocol and failure-injection tests.


## 2026-12-05 automation checkpoint

- Re-fetched PR #23 metadata and the complete changed-file list: PR remains open, draft, unmerged; branch `feat/document-processing-attempt-ownership`; head `087a95c1e6c9d5c02d6b80039215363eb2a64b1b`; 224 commits ahead and 0 behind `main`; 47 changed files (6,572 additions, 234 deletions).
- Run [#430](https://github.com/Sujeet-Kona/NEXORA/actions/runs/47351055873) completed successfully on that exact head: 690 passed, 2 skipped, 5 warnings in 136.57 seconds. Job `test` completed all 21 steps, including PostgreSQL service initialization, migrations, `pip-audit`, byte-compilation, pytest, and artifact upload. The pytest log reports 690 passed / 2 skipped; Qdrant remote compatibility warnings and two `datetime.utcnow()` deprecation warnings remain.
- Re-inspected `document_service.py`, `qdrant_repository.py`, recovery, generation worker, and the current lifecycle status. Confirmed deletion remains Qdrant purge -> SQL delete/commit -> local file deletion, without durable intent/retry; late accepted Qdrant writes can still recreate orphan vectors. Replacement correctly avoids purging active-generation vectors.
- The PR description still contained stale validation text saying Run #429 was in progress and did not record Run #430. Corrected the lifecycle status and PR validation record in this checkpoint.
- No application-code patch was made: the delayed-write guarantee still needs a controllable Qdrant upsert barrier and a defined visibility/fencing contract. Do not introduce a cleanup worker or deletion retry that can race un-fenced writes.

- Run [#431](https://github.com/Sujeet-Kona/NEXORA/actions/runs/47526413267) was triggered for documentation commit `9d92619ef06735d9ddba3a6deda4a521cbc659e5`; it was still in progress at the time of this checkpoint.

## 2026-12-06 automation checkpoint

- Re-fetched PR #23: remains open, draft, and unmerged; base `main`; head branch `feat/document-processing-attempt-ownership`; exact head `dac382efc35c47905e980490707d0787dbd4e0b8`. PR metadata reports 226 commits ahead, 0 behind, 47 changed files, 6,583 additions, and 234 deletions.
- Run [#432](https://github.com/Sujeet-Kona/NEXORA/actions/runs/47526438841) completed successfully on that exact head. The single `test` job completed all 21 steps: PostgreSQL 17 container initialization, checkout, Python setup, dependency installation, migrations, `pip-audit`, byte-compilation, pytest, artifact upload, and cleanup. Job logs show the test step passed; pytest count is inherited from the prior exact-head record and should not be inferred where this log excerpt does not expose its summary.
- Re-reviewed deletion, replacement, recovery, generation cleanup, and Qdrant generation upsert/delete. Confirmed deletion remains Qdrant purge -> SQL delete/commit -> local file removal; partial failure and late accepted-upsert windows remain. Replacement correctly avoids deleting active-generation vectors.
- Confirmed failed-generation cleanup still performs external delete and exact count verification while SQL locks are held, but that cannot fence an already accepted delayed upsert. Abandoned candidate listing remains discovery-only; no durable claim/retry state exists.
- No application-code change was made: available GitHub editing/Actions path does not provide a controllable Qdrant upsert barrier or an independently verified PostgreSQL+Qdrant race harness. Adding a retry worker before write fencing would be unsafe.
- Next required work: deterministic delayed-upsert tests, explicit tombstone/write visibility semantics, fencing that prevents stale workers from recreating deleted generations, then durable deletion intent and abandoned-generation reconciliation. Continue to preserve the previous active generation during version replacement.


## 2026-12-07 continuation checkpoint

- Re-fetched PR #23 metadata and changed-file inventory. PR remains open, draft, and unmerged; base `main`; head branch `feat/document-processing-attempt-ownership`; exact head before this documentation correction: `5fac16db4827392bd9c2900c94bf913faeae6a0b`; 227 commits ahead, 0 behind, 47 changed files (6,592 additions, 234 deletions).
- Run [#433](https://github.com/Sujeet-Kona/NEXORA/actions/runs/47659615057) passed on that exact head. Job `test` completed all 21 steps, including PostgreSQL 17 initialization, migrations, dependency installation, `pip-audit`, backend byte-compilation, pytest, and artifact upload. Job log confirms 690 passed, 2 skipped, 5 warnings in 135.59 seconds. No local tests were run.
- Re-reviewed `document_service.py`, generation processing, stale recovery, generation repository, Qdrant repository, deletion tests, and generation-processing tests. Confirmed deletion remains Qdrant purge -> SQL deletion/commit -> local-file deletion. A delayed accepted Qdrant upsert can still complete after purge; SQL row locking and attempt leases do not cancel an external request already accepted by Qdrant.
- Confirmed generation readiness and promotion are guarded by current SQL attempt/lease ownership and the document row lock, but this does not establish a cross-store write fence. Cleanup discovery remains read-only; cleanup claims/retries and durable deletion intent remain absent.
- Corrected the top-level review SHA and exact-head CI record in this document. This commit is documentation-only and will trigger a new CI run; do not treat Run #433 as validation of the new documentation commit.
- No application-code change was made in this checkpoint. The available GitHub Actions workflow starts PostgreSQL 17 but does not start a Qdrant service or expose a controllable accepted-but-delayed upsert barrier. The existing in-memory Qdrant tests are not sufficient to prove that distributed race. Next code milestone remains a Qdrant-backed deterministic barrier harness and a specified fencing/tombstone protocol before durable cleanup/deletion retries are implemented.


## 2026-12-09 follow-up engineering checkpoint

- Re-fetched PR #23 metadata, changed-file inventory, and exact-head Actions run. PR #23 remains open, draft, and unmerged; base `main`; head branch `feat/document-processing-attempt-ownership`; exact head `881bace6f6964c855996c4f6b12368bcd0c2c3b4`; 228 commits, 47 changed files (6,602 additions, 234 deletions).
- Exact-head run [#434](https://github.com/Sujeet-Kona/NEXORA/actions/runs/47888746139) completed successfully on that SHA. The single `test` job completed PostgreSQL service initialization, migrations, `pip-audit`, byte-compilation, pytest, and artifact upload. Job log confirms successful completion and artifact upload. This is not evidence of distributed write fencing.
- Re-fetched the complete changed-file list and reviewed the lifecycle status, generation-processing service/repository, Qdrant repository, document deletion/replacement service, and CI configuration. Confirmed generation processing still checks/renews the SQL lease immediately before each Qdrant upsert, but a request accepted by Qdrant can outlive the SQL ownership check. SQL row locks do not fence that already-issued external write.
- Confirmed document deletion still has no durable tombstone/intent and retry checkpoints; generation cleanup remains discovery-only / deliberately unwired. No automatic cleanup or deletion retry was added because it would still be vulnerable to delayed writes.
- Draft PR [#24](https://github.com/Sujeet-Kona/NEXORA/pull/24) remains open and unmerged, based on this PR #23 head. Its exact head `f4771bddd266892c76b976907480963914d2f166` passed Actions run [#435](https://github.com/Sujeet-Kona/NEXORA/actions/runs/48074849920). The job log confirms the pinned Qdrant 1.12.5 and PostgreSQL services initialized, and real Qdrant HTTP operations ran during tests; this adds integration coverage for generation-scoped upsert/search/count/delete but does not test accepted-but-delayed writes.
- The lifecycle status had not been advanced after Run #434 and omitted the PR #24 real-Qdrant CI result. This checkpoint corrects the review SHA and records both exact-SHA outcomes. No local tests are claimed.
- Remaining blocking work is unchanged: build a deterministic accepted-but-delayed Qdrant upsert barrier against the real service; define a durable per-document/generation external-write fence and deletion visibility contract; then add tombstone/deletion intent, retryable cleanup claims, and race/failure-injection tests. Do not enable reconciliation until those guarantees are proven.


## 2026-12-09 late-write compensation follow-up

- Draft PR [#25](https://github.com/Sujeet-Kona/NEXORA/pull/25), branch `fix/post-upsert-generation-fence`, is stacked on draft PR #24. Its exact head is `0c6fa7549dc7cac0e68c1ea91a8c8711d8cc3a00`; exact-head CI run [#452](https://github.com/Sujeet-Kona/NEXORA/actions/runs/48142494209) passed with PostgreSQL and Qdrant services: 702 passed, 0 failed, 6 warnings. Migrations, dependency audit (no known vulnerabilities), byte-compilation, pytest, and artifact upload completed. No local tests are claimed.
- PR #25 adds post-upsert lease renewal, strong Qdrant ordering for all document vector mutations, and conservative retention of generations when an upsert raises after possible acceptance. Cleanup discovery includes inactive failed and abandoned generations. This is best-effort compensation/discovery, not a durable reconciler or an external write fence.
- The current tests prove (a) an upsert that raises after the fake repository accepted the write is retained as an abandoned cleanup candidate and (b) lease loss detected after a synchronous upsert returns triggers scoped compensation. They do not prove a truly delayed Qdrant request completing after a concurrent document deletion.
- **Additional confirmed deletion race:** an accepted Qdrant upsert may still be in flight when the SQL lease expires. Recovery can return the document to PENDING and mark its generation abandoned. A concurrent delete then purges Qdrant and cascades away the document/generation rows. If the accepted upsert completes after the purge, the stale worker's post-upsert lease check fails, but compensation cannot find the deleted SQL generation row; orphan vectors may remain. SQL-authoritative retrieval hydration prevents these vectors from becoming authoritative answer content, but does not guarantee physical cleanup.
- Qdrant `ordering="strong"` serializes operations after they reach Qdrant; it cannot order a request that has not yet reached Qdrant relative to a delete that already completed. Do not treat strong ordering, one-shot delete/count, or post-upsert compensation as a complete cross-store fence.
- Next safe implementation sequence: (1) add a durable deletion tombstone/intent that survives document and generation row deletion; (2) define a bounded in-flight request/grace and visibility contract; (3) add retryable generation-scoped cleanup claims and checkpoints against the tombstone; (4) add a deterministic delayed-write-after-delete test against the real Qdrant service and PostgreSQL; (5) only then enable reconciliation. Preserve active generations during replacement and never delete another tenant's vectors.
- PR #25 remains draft/open/unmerged and depends on PR #24's Qdrant CI base. PR #23 remains draft/open/unmerged. No merge, deployment, migration execution, destructive operation, or local test run was performed in this checkpoint.


## 2026-12-11 engineering checkpoint

- Re-fetched PR #23 metadata and changed-file inventory. PR remains open, draft, and unmerged; base `main`; branch `feat/document-processing-attempt-ownership`; exact head `6ad4300a549fe7121422189446d5e8241f888c8f`; 233 commits, 47 changed files, 6,632 additions and 234 deletions.
- Exact-head GitHub Actions run [#460](https://github.com/Sujeet-Kona/NEXORA/actions/runs/48564448499) completed successfully on that SHA. The single `test` job completed PostgreSQL 17 service initialization, dependency installation, Alembic migrations, `pip-audit`, backend byte-compilation, pytest, and artifact upload. The job log reports **690 passed, 2 skipped, 5 warnings** in 136.73 seconds. Warnings include Qdrant server-version compatibility lookup, two test uses of deprecated `datetime.utcnow()`, and runner/action Node.js 20 deprecation notices. No local tests were run.
- PR #24 remains open/draft/unmerged on `test/qdrant-generation-ci`, exact head `f4771bddd266892c76b976907480963914d2f166`; exact-head run [#435](https://github.com/Sujeet-Kona/NEXORA/actions/runs/48074849920) remains the recorded Qdrant integration CI evidence (693 passed, 6 warnings). PR #24 is based on PR #23's older base SHA `881bace6f6964c855996c4f6b12368bcd0c2c3b4`, not the current PR #23 head.
- Re-reviewed the generation worker, recovery service, generation repository, document service, Qdrant repository, model constraints, README, and full PR changed-file inventory. The central cross-store race remains confirmed: lease renewal/SQL ownership checks occur before Qdrant upsert, but cannot fence a request already submitted to Qdrant. The current delete path still purges Qdrant before SQL deletion and removes the local file after SQL commit; it has no persisted intent/retry workflow. The cleanup candidate query is discovery-only, not a durable claim/reconciler.
- No safe application-code patch was made. The available GitHub edit/CI interface does not provide a controllable Qdrant upsert barrier or verified PostgreSQL+Qdrant race harness. Adding retries or automatic cleanup without fencing would increase the chance of deleting live vectors or recreating orphan vectors.
- Next required engineering step is a deterministic delayed-upsert integration harness plus a specified write-fencing/tombstone contract. Only after that should durable deletion intent, claim/lease retry, and abandoned-generation reconciliation be implemented. Preserve active-generation serving during replacement.


## 2026-12-13 exact-head verification and documentation correction

- Re-fetched PR #23 metadata: open, draft, unmerged; base `main`; head branch `feat/document-processing-attempt-ownership`; exact head `6287f94f2800f5f16459b3cdc5c0846a1e8d6ffc`. GitHub reports 234 commits, 48 changed files, 6,697 additions, and 234 deletions.
- Re-fetched the complete PR file inventory. The current PR adds four lifecycle migrations, generation/attempt repositories and services, retrieval and Qdrant changes, focused lifecycle tests, and lifecycle documentation. README explicitly states that PostgreSQL and Qdrant are not a distributed transaction and that automatic cleanup/deletion retries are not implemented.
- Exact-head Actions run [#463](https://github.com/Sujeet-Kona/NEXORA/actions/runs/48984501538) passed on `6287f94f2800f5f16459b3cdc5c0846a1e8d6ffc`. The exact check-run reports that SHA and completed successfully at 2026-12-12T14:21:21Z. The `test` job completed container initialization, checkout, Python setup, dependency installation, Alembic migrations, dependency security audit, backend byte-compilation, pytest, and artifact upload. The connector's job listing did not expose the pytest summary or downloadable logs, so no test count or warning count is asserted here.
- Corrected the stale top-level review SHA and CI record in this document. Earlier checkpoints remain historical and should not be mistaken for current-head evidence.
- Lifecycle hazards remain: no durable abandoned-generation cleanup claim/reconciler; no proven external-write fence against delayed Qdrant upserts; no durable deletion tombstone/intent and retry checkpoints; legacy indexing lacks lease/external-write fencing; SQL/Qdrant/local storage have partial-failure windows; processing remains an in-process background task.
- Next implementation blocker: the available GitHub editing and Actions interface does not expose a controllable accepted-but-delayed Qdrant upsert barrier or an inspectable disposable PostgreSQL+Qdrant concurrency harness. A safe application-code fence cannot be designed or validated by changing documentation or adding a mock-only test. Required next capability is an executable real-service delayed-write harness, followed by a specified durable write-admission/tombstone protocol and failure-injection tests.
- No local tests were run. No migrations were executed manually, no data was deleted, and no merge/deployment/force-push was performed. Passing exact-head CI does not establish distributed lifecycle correctness.
