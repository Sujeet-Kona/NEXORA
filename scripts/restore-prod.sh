#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
if [[ $# -ne 1 ]]; then echo "Usage: NEXORA_ENV_FILE=/secure/restore.env NEXORA_BACKUP_IDENTITY=/secure/age.key NEXORA_RESTORE_PROJECT=nexora-restore $0 /secure/backup-dir" >&2; exit 2; fi
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
COMPOSE_FILE="$ROOT_DIR/docker-compose.prod.yml"
ENV_FILE="${NEXORA_ENV_FILE:-}"
PROJECT="${NEXORA_RESTORE_PROJECT:-nexora-restore-$(date -u +%Y%m%d%H%M%S)}"
IDENTITY="${NEXORA_BACKUP_IDENTITY:-}"
BACKUP_DIR="$(cd "$1" && pwd)"
[[ -n "$ENV_FILE" && -f "$ENV_FILE" ]] || { echo "NEXORA_ENV_FILE must point to a separate restore env file." >&2; exit 2; }
[[ -n "$IDENTITY" && -f "$IDENTITY" ]] || { echo "NEXORA_BACKUP_IDENTITY must point to the age private identity file." >&2; exit 2; }
command -v age >/dev/null || { echo "Install age before restoring encrypted backups." >&2; exit 2; }
command -v curl >/dev/null || { echo "curl is required for the readiness check." >&2; exit 2; }
[[ ! -e "$BACKUP_DIR/.incomplete" ]] || { echo "Backup is marked incomplete." >&2; exit 2; }
[[ -f "$BACKUP_DIR/manifest.json" && -f "$BACKUP_DIR/SHA256SUMS" ]] || { echo "Backup manifest or checksums are missing." >&2; exit 2; }
(cd "$BACKUP_DIR" && sha256sum --check SHA256SUMS)
python3 - "$BACKUP_DIR/manifest.json" "$BACKUP_DIR" <<'PY'
import hashlib, json, sys
from pathlib import Path
manifest = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
root = Path(sys.argv[2])
if manifest.get("format_version") != 1: raise SystemExit("Unsupported backup manifest version")
expected = {"postgres.dump.age", "qdrant.snapshot.age", "uploads.tar.gz.age"}
artifacts = manifest.get("artifacts")
if not isinstance(artifacts, dict) or set(artifacts) != expected: raise SystemExit("Backup manifest artifact list is incomplete or unexpected")
for name in sorted(expected):
    path, metadata = root / name, artifacts[name]
    if not path.is_file(): raise SystemExit(f"Missing backup artifact: {name}")
    if metadata.get("size_bytes") != path.stat().st_size: raise SystemExit(f"Manifest size mismatch: {name}")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""): digest.update(chunk)
    if metadata.get("sha256") != digest.hexdigest(): raise SystemExit(f"Manifest SHA-256 mismatch: {name}")
PY
export API_BIND_ADDRESS=127.0.0.1
compose() { docker compose --project-name "$PROJECT" --env-file "$ENV_FILE" -f "$COMPOSE_FILE" "$@"; }
compose config -q
[[ -z "$(compose ps -q)" ]] || { echo "Restore project '$PROJECT' already has containers. Choose a new project name." >&2; exit 2; }
TEMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TEMP_DIR"' EXIT
for artifact in postgres.dump qdrant.snapshot uploads.tar.gz; do age --decrypt --identity "$IDENTITY" --output "$TEMP_DIR/$artifact" "$BACKUP_DIR/$artifact.age"; done
cp "$BACKUP_DIR/manifest.json" "$TEMP_DIR/manifest.json"

echo "Starting isolated PostgreSQL and Qdrant..."
compose up -d postgres qdrant
for attempt in $(seq 1 90); do
  if compose exec -T postgres sh -ec 'pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB"' >/dev/null 2>&1; then break; fi
  if [[ "$attempt" -eq 90 ]]; then echo "PostgreSQL did not become ready." >&2; exit 1; fi
  sleep 2
done
QDRANT_ID="$(compose ps -q qdrant)"
for attempt in $(seq 1 90); do
  HEALTH="$(docker inspect --format '{{.State.Health.Status}}' "$QDRANT_ID" 2>/dev/null || true)"
  [[ "$HEALTH" == "healthy" ]] && break
  if [[ "$attempt" -eq 90 ]]; then echo "Qdrant did not become healthy." >&2; exit 1; fi
  sleep 2
done

echo "Restoring PostgreSQL..."
compose exec -T postgres sh -ec 'pg_restore --exit-on-error --no-owner --no-acl --username="$POSTGRES_USER" --dbname="$POSTGRES_DB"' < "$TEMP_DIR/postgres.dump"

echo "Restoring local files and Qdrant snapshot..."
compose run --rm --no-deps -T --user 0:0 -v "$TEMP_DIR:/restore:ro" --entrypoint python api - <<'PY'
import hashlib,json,os,pwd
from pathlib import Path
import tarfile
from urllib.parse import quote
import httpx
storage=Path("/app/storage").resolve()
storage.mkdir(parents=True,exist_ok=True)
with tarfile.open("/restore/uploads.tar.gz","r:gz") as archive:
    for member in archive.getmembers():
        if member.issym() or member.islnk(): raise RuntimeError("Refusing links in uploaded-file backup")
        if not (storage/ member.name).resolve().is_relative_to(storage): raise RuntimeError("Refusing path traversal in uploaded-file backup")
    archive.extractall(storage,filter="data")
app=pwd.getpwnam("app")
for path in [storage,*storage.rglob("*")]: os.chown(path,app.pw_uid,app.pw_gid)
manifest=json.loads(Path("/restore/manifest.json").read_text(encoding="utf-8"))
if manifest.get("format_version") != 1: raise RuntimeError("Unsupported backup manifest version")
base=os.environ["QDRANT_URL"].rstrip("/")
collection=os.environ["QDRANT_COLLECTION"]
if manifest.get("qdrant_collection") != collection: raise RuntimeError("Restore QDRANT_COLLECTION does not match the backup manifest")
headers={"api-key":os.environ["QDRANT_API_KEY"]} if os.environ.get("QDRANT_API_KEY") else {}
snapshot=Path("/restore/qdrant.snapshot")
collection_present=manifest.get("qdrant_collection_present")
if not isinstance(collection_present,bool):
    # Backward compatibility for format_version=1 backups created before this flag.
    if "qdrant_collection_present" not in manifest and manifest.get("qdrant_snapshot_name"):
        collection_present=True
    else:
        raise RuntimeError("Backup manifest has no valid Qdrant collection-presence flag")
if not collection_present:
    if snapshot.stat().st_size != 0:
        raise RuntimeError("Backup marks Qdrant collection absent but snapshot artifact is not empty")
    print("Backup contains no Qdrant collection; skipping snapshot restore.")
else:
    if snapshot.stat().st_size == 0 or not manifest.get("qdrant_snapshot_name"):
        raise RuntimeError("Backup marks Qdrant collection present but its snapshot is missing")
    digest=hashlib.sha256()
    with snapshot.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""): digest.update(chunk)
    checksum=digest.hexdigest()
    url=f"{base}/collections/{quote(collection,safe='')}/snapshots/upload?priority=snapshot"
    with httpx.Client(timeout=httpx.Timeout(600.0,connect=10.0),headers=headers) as client:
        with snapshot.open("rb") as stream: response=client.post(url,files={"snapshot":(snapshot.name,stream,"application/octet-stream")})
        response.raise_for_status()
        client.get(f"{base}/collections/{quote(collection,safe='')}").raise_for_status()
    print(f"Qdrant snapshot restored; SHA-256={checksum}")
PY

compose up -d api
PORT_MAPPING="$(compose port api 8000)"
case "$PORT_MAPPING" in 127.0.0.1:*|\[::1\]:*) ;; *) echo "Restore API port is not loopback-bound ($PORT_MAPPING)." >&2; exit 1 ;; esac
PORT="${PORT_MAPPING##*:}"
for attempt in $(seq 1 90); do
  if curl --fail --silent "http://127.0.0.1:$PORT/readyz" >/dev/null; then
    echo "Restore stack is ready at http://127.0.0.1:$PORT"
    echo "Complete authenticated document-count, source-file and RAG-citation checks before accepting this restore."
    echo "The isolated stack is intentionally left running for inspection."
    exit 0
  fi
  if [[ "$attempt" -eq 90 ]]; then echo "Restored API did not become ready; inspect the isolated project's logs." >&2; exit 1; fi
  sleep 2
done
