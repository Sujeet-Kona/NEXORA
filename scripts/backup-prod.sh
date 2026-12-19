#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
if [[ $# -ne 1 ]]; then echo "Usage: NEXORA_ENV_FILE=/secure/prod.env NEXORA_BACKUP_RECIPIENT=age1... $0 /secure/backup-dir" >&2; exit 2; fi
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
COMPOSE_FILE="$ROOT_DIR/docker-compose.prod.yml"
ENV_FILE="${NEXORA_ENV_FILE:-}"
PROJECT="${NEXORA_COMPOSE_PROJECT:-nexora}"
RECIPIENT="${NEXORA_BACKUP_RECIPIENT:-}"
BACKUP_DIR="$1"
[[ -n "$ENV_FILE" && -f "$ENV_FILE" ]] || { echo "NEXORA_ENV_FILE must point to the production Compose env file." >&2; exit 2; }
[[ -n "$RECIPIENT" ]] || { echo "NEXORA_BACKUP_RECIPIENT (age recipient) is required." >&2; exit 2; }
command -v age >/dev/null || { echo "Install age before creating encrypted backups." >&2; exit 2; }
command -v docker >/dev/null || { echo "Docker is required." >&2; exit 2; }
mkdir -p "$BACKUP_DIR"
BACKUP_DIR="$(cd "$BACKUP_DIR" && pwd)"
[[ -z "$(find "$BACKUP_DIR" -mindepth 1 -maxdepth 1 -print -quit)" ]] || { echo "Backup directory must be empty: $BACKUP_DIR" >&2; exit 2; }
chmod 700 "$BACKUP_DIR"
compose() { docker compose --project-name "$PROJECT" --env-file "$ENV_FILE" -f "$COMPOSE_FILE" "$@"; }
compose config -q
touch "$BACKUP_DIR/.incomplete"
API_STOPPED=0
cleanup() {
  local status=$?
  rm -f "$BACKUP_DIR/postgres.dump" "$BACKUP_DIR/qdrant.snapshot" "$BACKUP_DIR/uploads.tar.gz"
  if [[ "$API_STOPPED" -eq 1 ]]; then
    if ! compose start api >/dev/null 2>&1; then
      echo "ERROR: could not restart API; start it manually. Backup remains marked incomplete." >&2
      status=1
    else
      API_STOPPED=0
    fi
  fi
  if [[ "$status" -ne 0 ]]; then
    touch "$BACKUP_DIR/.incomplete"
  fi
  return "$status"
}
trap cleanup EXIT

echo "Stopping API to quiesce document workers and writes..."
# Set this before the stop request: Compose can report a partial failure after
# it has already stopped the container, so the EXIT trap must still try to
# restore service availability.
API_STOPPED=1
compose stop --timeout 300 api
echo "Dumping PostgreSQL..."
compose exec -T postgres sh -ec 'pg_dump --format=custom --no-owner --no-acl --username="$POSTGRES_USER" --dbname="$POSTGRES_DB"' > "$BACKUP_DIR/postgres.dump"
test -s "$BACKUP_DIR/postgres.dump"

echo "Creating and downloading Qdrant snapshot..."
compose run --rm --no-deps -T --user 0:0 -v "$BACKUP_DIR:/backup" --entrypoint python api - <<'PY'
import json, os, sys
from pathlib import Path
from urllib.parse import quote
import httpx
base=os.environ["QDRANT_URL"].rstrip("/")
collection=os.environ["QDRANT_COLLECTION"]
headers={"api-key":os.environ["QDRANT_API_KEY"]} if os.environ.get("QDRANT_API_KEY") else {}
target=Path("/backup/qdrant.snapshot")
with httpx.Client(timeout=httpx.Timeout(600.0,connect=10.0),headers=headers) as client:
    collection_response=client.get(f"{base}/collections/{quote(collection,safe='')}")
    if collection_response.status_code == 404:
        target.touch()
        metadata={"collection":collection,"collection_present":False,"snapshot_name":None,"size":0}
    else:
        collection_response.raise_for_status()
        created=client.post(f"{base}/collections/{quote(collection,safe='')}/snapshots")
        created.raise_for_status()
        snapshot=created.json().get("result",{}).get("name")
        if not snapshot: raise RuntimeError("Qdrant did not return a snapshot name")
        url=f"{base}/collections/{quote(collection,safe='')}/snapshots/{quote(snapshot,safe='')}"
        try:
            with client.stream("GET",url) as response:
                response.raise_for_status()
                with target.open("wb") as output:
                    for chunk in response.iter_bytes(): output.write(chunk)
            if target.stat().st_size==0: raise RuntimeError("Downloaded Qdrant snapshot is empty")
        finally:
            try:
                deleted=client.delete(f"{base}/collections/{quote(collection,safe='')}/snapshots/{quote(snapshot,safe='')}")
                deleted.raise_for_status()
            except httpx.HTTPError as exc:
                print(f"Warning: could not remove temporary Qdrant snapshot: {type(exc).__name__}",file=sys.stderr)
        metadata={"collection":collection,"collection_present":True,"snapshot_name":snapshot,"size":target.stat().st_size}
    Path("/backup/qdrant.json").write_text(json.dumps(metadata,indent=2),encoding="utf-8")
PY

echo "Archiving uploaded source files..."
compose run --rm --no-deps -T --user 0:0 -v "$BACKUP_DIR:/backup" --entrypoint python api - <<'PY'
from pathlib import Path
import tarfile
storage=Path("/app/storage")
if not storage.is_dir(): raise SystemExit("Configured local document storage directory is missing")
with tarfile.open("/backup/uploads.tar.gz","w:gz") as archive: archive.add(storage,arcname=".",recursive=True)
if Path("/backup/uploads.tar.gz").stat().st_size==0: raise SystemExit("Uploaded-file archive is empty")
PY

echo "Encrypting backup artifacts with age..."
for artifact in postgres.dump qdrant.snapshot uploads.tar.gz; do
  age --recipient "$RECIPIENT" --output "$BACKUP_DIR/$artifact.age" "$BACKUP_DIR/$artifact"
  rm -f "$BACKUP_DIR/$artifact"
done
GIT_COMMIT="$(git -C "$ROOT_DIR" rev-parse HEAD 2>/dev/null || echo unknown)"
compose run --rm --no-deps -T --user 0:0 -v "$BACKUP_DIR:/backup" -e "NEXORA_GIT_COMMIT=$GIT_COMMIT" --entrypoint python api - <<'PY'
import hashlib,json,os
from datetime import datetime,timezone
from pathlib import Path
root=Path("/backup")
qdrant=json.loads((root/"qdrant.json").read_text(encoding="utf-8"))
artifacts=["postgres.dump.age","qdrant.snapshot.age","uploads.tar.gz.age"]
def sha256_file(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream,"sha256").hexdigest()
manifest={"format_version":1,"created_at":datetime.now(timezone.utc).isoformat(),"application_commit":os.environ.get("NEXORA_GIT_COMMIT","unknown"),"postgres_image":"postgres:17","qdrant_image":"qdrant/qdrant:v1.19.1","qdrant_collection":qdrant["collection"],"qdrant_collection_present":qdrant["collection_present"],"qdrant_snapshot_name":qdrant["snapshot_name"],"artifacts":{name:{"size_bytes":(root/name).stat().st_size,"sha256":sha256_file(root/name)} for name in artifacts}}
(root/"manifest.json").write_text(json.dumps(manifest,indent=2)+"\n",encoding="utf-8")
PY
(cd "$BACKUP_DIR" && sha256sum postgres.dump.age qdrant.snapshot.age uploads.tar.gz.age > SHA256SUMS)
# Do not mark the backup complete until the production API has restarted.
compose start api
API_STOPPED=0
rm -f "$BACKUP_DIR/.incomplete"
trap - EXIT
echo "Encrypted backup created: $BACKUP_DIR"
echo "Copy this directory to storage outside the VM; remote upload is not automated."
