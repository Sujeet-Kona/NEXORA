# Backup and restore

This procedure covers the single-host production Compose deployment: PostgreSQL 17, Qdrant 1.19.1 and local uploaded-file storage.

## Consistency model

The backup script stops the API with a 300-second graceful-shutdown allowance, then captures PostgreSQL, the configured Qdrant collection (if it exists) and `/app/storage`. If the collection is absent, the manifest records that state and the encrypted snapshot artifact is an empty marker; this is valid for a fresh installation with no indexed documents. This creates a maintenance window: queries and uploads are unavailable while the backup runs. Do not run external writers against PostgreSQL or Qdrant during the operation. The script attempts to restart the API on success or failure. If shutdown times out, inspect worker state and logs before treating the backup as consistent.

## Encryption and prerequisites

Install Docker Compose v2, `age`, Git and standard shell utilities. Keep the age private identity offline or in a separate secure secret store. The backup script encrypts each data artifact with age and does not store credentials in the repository.

The backup directory must be empty and protected (mode 0700). Copy the resulting encrypted directory to storage outside the VM. **A backup left only on the VM does not protect against VM or disk loss.** Remote copy/object-storage automation is not included because account, destination and free-tier eligibility are deployment-specific.

## Create a backup

Use the same Compose project name as the live stack:

```bash
export NEXORA_ENV_FILE=/secure/nexora-prod.env
export NEXORA_COMPOSE_PROJECT=nexora
export NEXORA_BACKUP_RECIPIENT='age1...'
./scripts/backup-prod.sh /secure/backups/nexora-$(date -u +%Y%m%dT%H%M%SZ)
```

The output contains encrypted PostgreSQL, Qdrant and upload artifacts, plus `qdrant.json`, `manifest.json` and `SHA256SUMS`. Plaintext intermediate artifacts are removed before the script completes.

## Restore into an isolated Compose project

Use a **separate restore env file** with a new strong JWT secret, a unique PostgreSQL password, and an unused API port. Keep `QDRANT_COLLECTION` equal to the backed-up collection. The restore project receives separate project-scoped containers and named volumes; it does not reuse or stop production. The restore script forces the API bind address to loopback.

```bash
export NEXORA_ENV_FILE=/secure/nexora-restore.env
export NEXORA_BACKUP_IDENTITY=/secure/age-identity.txt
export NEXORA_RESTORE_PROJECT=nexora-restore-drill
./scripts/restore-prod.sh /secure/backups/nexora-YYYYMMDDTHHMMSSZ
```

The script verifies encrypted-artifact checksums, decrypts into a private temporary directory, starts isolated PostgreSQL/Qdrant services, restores the database and files, then restores the Qdrant snapshot only when the manifest says the collection existed. A backup that records no collection safely skips snapshot upload. It then starts the API and checks `/readyz`. It intentionally leaves the isolated stack running for inspection.

After readiness, complete the application-level drill manually:

1. Compare organization, document, generation and cleanup-job counts with backup-time records.
2. Verify every restored document storage key resolves to a readable file.
3. Verify Qdrant collection status, vector count and organization/document/generation payload fields.
4. Sign in with a test account and verify tenant scoping.
5. Query a known document and verify citations resolve to the expected source passage.
6. Restart the isolated services and repeat readiness and retrieval checks.
7. Record elapsed restore time and backup age to establish measured RTO/RPO.

Do not delete the source deployment or its volumes during a restore drill. Remove only the isolated restore project after checking its name:

```bash
docker compose --project-name "$NEXORA_RESTORE_PROJECT" --env-file "$NEXORA_ENV_FILE" -f docker-compose.prod.yml down -v
```

## Limitations and operating targets

- Backups cover the configured single Qdrant collection. Extend the procedure if aliases or additional collections are introduced.
- Restore snapshots to the same Qdrant minor version or a compatible next minor version; this deployment pins `qdrant/qdrant:v1.19.1`.
- The scripts do not upload off-host, rotate retention, schedule jobs or measure RTO/RPO. Configure an encrypted off-host copy and retention policy before relying on disaster recovery.
- No restore drill is claimed until these scripts run in an isolated project and the application-level checks pass.
- Initial operating target: daily encrypted backup and at least one off-host copy. RPO is bounded by the last successful off-host backup; RTO remains unmeasured until a timed drill.
