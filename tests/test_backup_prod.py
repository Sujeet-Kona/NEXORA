from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]


FAKE_DOCKER = r"""#!/usr/bin/env python3
import hashlib
import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
failure = os.environ.get("NEXORA_FAKE_DOCKER_FAILURE", "")
log_path = Path(os.environ["NEXORA_FAKE_DOCKER_LOG"])
with log_path.open("a", encoding="utf-8") as log:
    log.write(" ".join(args) + "\n")

if "config" in args:
    raise SystemExit(0)

if "stop" in args:
    raise SystemExit(19 if failure == "stop" else 0)

if "exec" in args:
    if failure == "postgres_dump":
        raise SystemExit(20)
    sys.stdout.buffer.write(b"mock postgres custom-format dump")
    raise SystemExit(0)

if "run" in args:
    mounts = [value for value in args if value.endswith(":/backup")]
    if len(mounts) != 1:
        raise SystemExit("expected one backup bind mount")
    backup = Path(mounts[0][:-len(":/backup")])
    state_file = Path(os.environ["NEXORA_FAKE_DOCKER_STATE"])
    run_number = int(state_file.read_text() or "0") + 1 if state_file.exists() else 1
    state_file.write_text(str(run_number), encoding="utf-8")

    expected_failure = {1: "qdrant", 2: "uploads", 3: "manifest"}.get(run_number)
    if failure == expected_failure:
        raise SystemExit(21)

    if run_number == 1:
        (backup / "qdrant.snapshot").write_bytes(b"mock qdrant snapshot")
        (backup / "qdrant.json").write_text(
            json.dumps({
                "collection": "nexora_document_chunks",
                "collection_present": True,
                "snapshot_name": "snapshot-1",
                "size": len(b"mock qdrant snapshot"),
            }),
            encoding="utf-8",
        )
    elif run_number == 2:
        (backup / "uploads.tar.gz").write_bytes(b"mock uploaded files archive")
    elif run_number == 3:
        names = ("postgres.dump.age", "qdrant.snapshot.age", "uploads.tar.gz.age")
        artifacts = {}
        for name in names:
            path = backup / name
            data = path.read_bytes()
            artifacts[name] = {
                "size_bytes": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
            }
        (backup / "manifest.json").write_text(
            json.dumps({
                "format_version": 1,
                "application_commit": "unknown",
                "qdrant_collection": "nexora_document_chunks",
                "qdrant_collection_present": True,
                "qdrant_snapshot_name": "snapshot-1",
                "artifacts": artifacts,
            }),
            encoding="utf-8",
        )
    else:
        raise SystemExit(f"unexpected docker compose run number: {run_number}")
    raise SystemExit(0)

if "start" in args:
    raise SystemExit(22 if failure == "start" else 0)

raise SystemExit(0)
"""


FAKE_AGE = r"""#!/usr/bin/env python3
import os
import shutil
import sys
from pathlib import Path

if os.environ.get("NEXORA_FAKE_AGE_FAILURE") == "1":
    raise SystemExit(23)
args = sys.argv[1:]
output = Path(args[args.index("--output") + 1])
source = Path(args[-1])
shutil.copyfile(source, output)
"""


def _prepare_backup_run(
    tmp_path: Path,
    *,
    docker_failure: str = "",
    age_failure: bool = False,
) -> tuple[subprocess.CompletedProcess[str], Path, str]:
    repo = tmp_path / "repo"
    scripts = repo / "scripts"
    scripts.mkdir(parents=True)
    shutil.copy2(ROOT / "scripts" / "backup-prod.sh", scripts / "backup-prod.sh")
    (repo / "docker-compose.prod.yml").write_text(
        "services:\n  api: {}\n", encoding="utf-8"
    )

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    for name, source in (("docker", FAKE_DOCKER), ("age", FAKE_AGE)):
        executable = fake_bin / name
        executable.write_text(source, encoding="utf-8")
        executable.chmod(0o755)

    env_file = tmp_path / "production.env"
    env_file.write_text("TEST_ONLY=true\n", encoding="utf-8")
    backup_dir = tmp_path / "backup"
    log_path = tmp_path / "docker.log"
    state_path = tmp_path / "docker-run-count"

    env = os.environ.copy()
    env.update(
        {
            "PATH": f"{fake_bin}{os.pathsep}{env.get('PATH', '')}",
            "NEXORA_ENV_FILE": str(env_file),
            "NEXORA_BACKUP_RECIPIENT": "age1mockrecipient",
            "NEXORA_COMPOSE_PROJECT": "nexora-test",
            "NEXORA_FAKE_DOCKER_FAILURE": docker_failure,
            "NEXORA_FAKE_DOCKER_LOG": str(log_path),
            "NEXORA_FAKE_DOCKER_STATE": str(state_path),
            "NEXORA_FAKE_AGE_FAILURE": "1" if age_failure else "0",
        }
    )

    result = subprocess.run(
        ["bash", str(scripts / "backup-prod.sh"), str(backup_dir)],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    log = log_path.read_text(encoding="utf-8") if log_path.exists() else ""
    return result, backup_dir, log


def test_backup_marks_complete_only_after_api_restart(tmp_path: Path):
    result, backup_dir, log = _prepare_backup_run(tmp_path)

    assert result.returncode == 0, result.stderr
    assert not (backup_dir / ".incomplete").exists()
    assert (backup_dir / "manifest.json").is_file()
    assert (backup_dir / "SHA256SUMS").is_file()
    for artifact in (
        "postgres.dump.age",
        "qdrant.snapshot.age",
        "uploads.tar.gz.age",
    ):
        assert (backup_dir / artifact).is_file()
        assert not (backup_dir / artifact.removesuffix(".age")).exists()
    assert log.count("start api") == 1
    assert "Encrypted backup created:" in result.stdout


@pytest.mark.parametrize("docker_failure", ["stop", "postgres_dump"])
def test_backup_failure_keeps_incomplete_marker_and_attempts_api_recovery(
    tmp_path: Path,
    docker_failure: str,
):
    result, backup_dir, log = _prepare_backup_run(
        tmp_path,
        docker_failure=docker_failure,
    )

    assert result.returncode != 0
    assert (backup_dir / ".incomplete").is_file()
    assert log.count("start api") == 1
    for plaintext in ("postgres.dump", "qdrant.snapshot", "uploads.tar.gz"):
        assert not (backup_dir / plaintext).exists()


def test_encryption_failure_restarts_api_and_keeps_backup_incomplete(
    tmp_path: Path,
):
    result, backup_dir, log = _prepare_backup_run(
        tmp_path,
        age_failure=True,
    )

    assert result.returncode != 0
    assert (backup_dir / ".incomplete").is_file()
    assert log.count("start api") == 1
    for plaintext in ("postgres.dump", "qdrant.snapshot", "uploads.tar.gz"):
        assert not (backup_dir / plaintext).exists()


def test_api_restart_failure_never_marks_backup_complete(tmp_path: Path):
    result, backup_dir, log = _prepare_backup_run(
        tmp_path,
        docker_failure="start",
    )

    assert result.returncode != 0
    assert (backup_dir / ".incomplete").is_file()
    assert log.count("start api") == 2
    assert "could not restart API" in result.stderr
