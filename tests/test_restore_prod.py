from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

FAKE_DOCKER = r"""#!/usr/bin/env python3
import os
import sys
from pathlib import Path
args = sys.argv[1:]
with Path(os.environ["NEXORA_FAKE_DOCKER_LOG"]).open("a", encoding="utf-8") as log:
    log.write(" ".join(args) + "\n")
if "config" in args:
    raise SystemExit(0)
if "ps" in args:
    print("")
    raise SystemExit(0)
if "up" in args:
    raise SystemExit(0)
if "exec" in args:
    sys.stdin.read()
    raise SystemExit(0)
if "inspect" in args:
    print("healthy")
    raise SystemExit(0)
if "run" in args:
    sys.stdin.read()
    raise SystemExit(0)
if "port" in args:
    print("127.0.0.1:18001")
    raise SystemExit(0)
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
shutil.copyfile(Path(args[-1]), output)
"""

FAKE_CURL = r"""#!/usr/bin/env python3
import os
import sys
with open(os.environ["NEXORA_FAKE_CURL_LOG"], "a", encoding="utf-8") as log:
    log.write(" ".join(sys.argv[1:]) + "\n")
raise SystemExit(0)
"""

FAKE_SLEEP = "#!/usr/bin/env sh\nexit 0\n"


def _prepare_restore(tmp_path: Path, *, age_failure: bool = False, incomplete: bool = False, corrupt_checksum: bool = False):
    repo = tmp_path / "repo"
    scripts = repo / "scripts"
    scripts.mkdir(parents=True)
    shutil.copy2(ROOT / "scripts" / "restore-prod.sh", scripts / "restore-prod.sh")
    (repo / "docker-compose.prod.yml").write_text(
        "services:\n  postgres: {}\n  qdrant: {}\n  api: {}\n", encoding="utf-8"
    )
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    for name, source in (("docker", FAKE_DOCKER), ("age", FAKE_AGE), ("curl", FAKE_CURL), ("sleep", FAKE_SLEEP)):
        executable = fake_bin / name
        executable.write_text(source, encoding="utf-8")
        executable.chmod(0o755)
    env_file = tmp_path / "restore.env"
    env_file.write_text("TEST_ONLY=true\n", encoding="utf-8")
    identity = tmp_path / "age-identity.txt"
    identity.write_text("AGE-SECRET-KEY-1TESTONLY\n", encoding="utf-8")
    backup = tmp_path / "backup"
    backup.mkdir()
    artifacts = {}
    for name, data in (
        ("postgres.dump.age", b"encrypted postgres"),
        ("qdrant.snapshot.age", b"encrypted qdrant"),
        ("uploads.tar.gz.age", b"encrypted uploads"),
    ):
        (backup / name).write_bytes(data)
        artifacts[name] = {"size_bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    manifest = {
        "format_version": 1,
        "qdrant_collection": "nexora_document_chunks",
        "qdrant_collection_present": True,
        "qdrant_snapshot_name": "snapshot-1",
        "artifacts": artifacts,
    }
    (backup / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    checksums = []
    for name in sorted((*artifacts, "manifest.json")):
        digest = hashlib.sha256((backup / name).read_bytes()).hexdigest()
        checksums.append(f"{digest}  {name}")
    (backup / "SHA256SUMS").write_text("\n".join(checksums) + "\n", encoding="utf-8")
    if incomplete:
        (backup / ".incomplete").write_text("incomplete\n", encoding="utf-8")
    if corrupt_checksum:
        (backup / "postgres.dump.age").write_bytes(b"tampered")
    docker_log = tmp_path / "docker.log"
    curl_log = tmp_path / "curl.log"
    env = os.environ.copy()
    env.update({
        "PATH": f"{fake_bin}{os.pathsep}{env.get('PATH', '')}",
        "NEXORA_ENV_FILE": str(env_file),
        "NEXORA_BACKUP_IDENTITY": str(identity),
        "NEXORA_RESTORE_PROJECT": "nexora-restore-contract-test",
        "NEXORA_FAKE_DOCKER_LOG": str(docker_log),
        "NEXORA_FAKE_CURL_LOG": str(curl_log),
        "NEXORA_FAKE_AGE_FAILURE": "1" if age_failure else "0",
    })
    return repo, scripts / "restore-prod.sh", backup, env, docker_log, curl_log


def _run_restore(script: Path, backup: Path, repo: Path, env: dict[str, str]):
    return subprocess.run(
        ["bash", str(script), str(backup)], cwd=repo, env=env,
        capture_output=True, text=True, timeout=30, check=False,
    )


def test_restore_requires_exactly_one_backup_argument(tmp_path: Path):
    repo, script, _backup, env, docker_log, _ = _prepare_restore(tmp_path)
    result = subprocess.run(
        ["bash", str(script)], cwd=repo, env=env,
        capture_output=True, text=True, timeout=10, check=False,
    )
    assert result.returncode == 2
    assert "Usage:" in result.stderr
    assert not docker_log.exists()


def test_restore_rejects_incomplete_backup_before_starting_services(tmp_path: Path):
    repo, script, backup, env, docker_log, _ = _prepare_restore(tmp_path, incomplete=True)
    result = _run_restore(script, backup, repo, env)
    assert result.returncode != 0
    assert "incomplete" in result.stderr.lower()
    assert not docker_log.exists()


def test_restore_rejects_tampered_backup_before_starting_services(tmp_path: Path):
    repo, script, backup, env, docker_log, _ = _prepare_restore(tmp_path, corrupt_checksum=True)
    result = _run_restore(script, backup, repo, env)
    assert result.returncode != 0
    assert not docker_log.exists()


def test_restore_decryption_failure_never_starts_restore_services(tmp_path: Path):
    repo, script, backup, env, docker_log, _ = _prepare_restore(tmp_path, age_failure=True)
    result = _run_restore(script, backup, repo, env)
    assert result.returncode != 0
    commands = docker_log.read_text(encoding="utf-8").splitlines()
    assert not any("up -d" in line for line in commands)


def test_restore_uses_isolated_project_and_restores_in_dependency_order(tmp_path: Path):
    repo, script, backup, env, docker_log, curl_log = _prepare_restore(tmp_path)
    result = _run_restore(script, backup, repo, env)
    assert result.returncode == 0, result.stderr
    assert "intentionally left running" in result.stdout
    commands = docker_log.read_text(encoding="utf-8").splitlines()
    assert all("--project-name nexora-restore-contract-test" in line for line in commands if line.startswith("compose "))
    postgres_qdrant = next(i for i, line in enumerate(commands) if "up -d postgres qdrant" in line)
    pg_restore = next(i for i, line in enumerate(commands) if "pg_restore" in line)
    files_and_vectors = next(i for i, line in enumerate(commands) if "run --rm" in line)
    api_start = next(i for i, line in enumerate(commands) if "up -d api" in line)
    assert postgres_qdrant < pg_restore < files_and_vectors < api_start
    assert "http://127.0.0.1:18001/readyz" in curl_log.read_text(encoding="utf-8")
