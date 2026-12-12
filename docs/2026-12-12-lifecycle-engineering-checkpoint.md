# NEXORA lifecycle engineering checkpoint — 2026-12-12

This checkpoint supplements `docs/document-processing-lifecycle-current-status.md`. It does not replace earlier historical evidence.

## PR state

- PR #23 remains open, draft, and unmerged.
- Branch: `feat/document-processing-attempt-ownership`
- Previous code/documentation head: `091ba65734d091ae41693d2340b5724038287196`
- Base: `main`; 235 commits; 48 changed files; 6,696 additions / 234 deletions.
- Exact-head Actions run #461: [CI](https://github.com/Sujeet-Kona/NEXORA/actions/runs/48798335537), success. Job `test` completed PostgreSQL initialization, migrations, dependency audit, byte-compilation, pytest, and artifact upload. Pytest: 690 passed, 2 skipped, 5 warnings (119.02s). No local tests are claimed.
- This checkpoint file was committed as `3e6c5344cf70c5c08a12124a40d05f7f14d14846`. No PR-triggered CI run for that new documentation SHA was returned at the time of verification.

## Stacked lifecycle work

All remain draft/open/unmerged:

| PR | Branch | Exact head | Exact-head CI |
|---|---|---|---|
| #24 | `test/qdrant-generation-ci` | `f4771bddd266892c76b976907480963914d2f166` | #435 success; 693 passed, 6 warnings |
| #25 | `fix/post-upsert-generation-fence` | `0c6fa7549dc7cac0e68c1ea91a8c8711d8cc3a00` | #452 success; 702 passed, 6 warnings |
| #26 | `test/qdrant-delayed-write-delete-barrier` | `2cafe49c391547bf588e575488789960d597f50d` | #458 success, but its original run did not execute real-Qdrant integration (service absent) |
| #27 | `ci/enable-real-qdrant-integration` | `538e1a89f85581791eead6461741e9ecc8a0cb34` | #459 success; 701 passed, 1 xfailed, 2 warnings |

PR #27 corrects the CI gap by provisioning Qdrant 1.19.1, waiting for its health endpoint, and removing a model download from the basic infrastructure test. The #459 job log confirms the Qdrant service became healthy, the test process received `QDRANT_URL=http://localhost:6333`, and pytest reported 701 passed / 1 xfailed / 2 warnings. This is the first confirmed CI execution of the delayed-write barrier test against the real Qdrant service. The strict xfail is expected: it documents the still-unfixed delayed-write-after-delete race. The Qdrant service log confirms the HTTP service was running and accepted integration operations.

PR #25's post-upsert lease recheck and strong Qdrant ordering are compensation improvements, not a distributed write fence. Strong ordering cannot order a request that has not yet reached Qdrant ahead of a delete already completed. PR #26's barrier test is intentionally strict-xfail until a real fence is implemented.

## Current lifecycle checklist

- [x] Attempt-owned SQL claims/leases and guarded transitions.
- [x] Generation-isolated staging and active-generation retrieval.
- [x] Tenant/document/generation/chunk identity validation before SQL hydration.
- [x] Legacy processor claim guard and exclusion from automatic lease-less stale recovery.
- [x] Post-upsert lease recheck and conservative uncertain-write retention (PR #25).
- [x] Real-Qdrant CI service and delayed-write barrier test execution (PR #27 / #26).
- [ ] Durable external-write fencing/tombstone protocol that survives document-row deletion.
- [ ] Durable deletion intent, retry checkpoints, and file-store compensation.
- [ ] Durable abandoned-generation cleanup claims/reconciler with idempotent retries.
- [ ] Legacy processor external-write fence or removal of remaining benchmark/evaluation callsites.
- [ ] Migration upgrade/downgrade review and final README/docs audit.
- [ ] Convert the strict-xfail real-Qdrant delayed-write test to a normal passing regression; exact-head CI on the final implementation.

## Blocking correctness finding

A Qdrant request can be delayed before reaching the server. A generation-scoped delete may complete first; the delayed upsert can then arrive and recreate points. SQL lease checks, post-upsert compensation, Qdrant strong ordering, and a one-time delete/count do not prevent this ordering. Deleting the document/generation SQL rows also removes the worker's ability to locate a compensation target.

The required next design is a durable tombstone/write-admission fence whose state survives document-row deletion, a bounded in-flight request visibility/grace contract, and retryable cleanup keyed by immutable tenant/document/generation identity. A reconciler must not be enabled until the real-Qdrant barrier test passes without xfail and deletion/late-write failure-injection tests pass.

## Safety / validation notes

- PR #23 CI #461 does not include the real-Qdrant service; use PR #27's exact-head run for Qdrant barrier evidence.
- PR #24–#27 are stacked; preserve their branch relationships and do not merge/rebase/force-push automatically.
- No local tests, production deployment, migration execution, destructive operation, merge, or data deletion was performed.
- Passing CI is not proof of full distributed lifecycle correctness or production readiness.
