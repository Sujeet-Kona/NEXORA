from pathlib import Path


def test_production_compose_is_project_scoped_and_keeps_databases_private():
    compose = (
        Path(__file__).resolve().parents[1] / "docker-compose.prod.yml"
    ).read_text(encoding="utf-8")

    assert "container_name:" not in compose
    assert '"${API_BIND_ADDRESS:-127.0.0.1}:${API_PORT:-8000}:8000"' in compose
    assert compose.count("    ports:") == 1
    assert "DATABASE_URL: postgresql+psycopg://${POSTGRES_USER:-nexora}@postgres:5432/" in compose
    entrypoint = (Path(__file__).resolve().parents[1] / "docker-entrypoint.sh").read_text(encoding="utf-8")
    assert "settings.resolved_database_url" in entrypoint
    assert "POSTGRES_PASSWORD: ${POSTGRES_PASSWORD:?set POSTGRES_PASSWORD" in compose
    assert "${POSTGRES_PASSWORD}@" not in compose


def test_production_proxy_and_recovery_scripts_are_present_and_parse():
    root = Path(__file__).resolve().parents[1]
    caddy = (root / "deploy" / "Caddyfile").read_text(encoding="utf-8")
    assert "reverse_proxy 127.0.0.1:8000" in caddy
    assert "Strict-Transport-Security" in caddy

    import subprocess

    for script_name in ("backup-prod.sh", "restore-prod.sh"):
        script = root / "scripts" / script_name
        result = subprocess.run(
            ["bash", "-n", str(script)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr


def test_backup_and_restore_scripts_require_encryption_and_loopback_restore():
    root = Path(__file__).resolve().parents[1]
    backup = (root / "scripts" / "backup-prod.sh").read_text(encoding="utf-8")
    restore = (root / "scripts" / "restore-prod.sh").read_text(encoding="utf-8")
    assert "NEXORA_BACKUP_RECIPIENT" in backup
    assert "age --recipient" in backup
    assert "pg_dump" in backup
    assert "/collections/" in backup and "/snapshots" in backup
    assert "NEXORA_BACKUP_IDENTITY" in restore
    assert "sha256sum --check" in restore
    assert "API_BIND_ADDRESS=127.0.0.1" in restore
    assert "snapshots/upload" in restore
    assert "hashlib.file_digest" in backup
    assert "collection_response.status_code == 404" in backup
    assert '"collection_present":False' in backup
    assert '"qdrant_collection_present":qdrant["collection_present"]' in backup
    assert 'finally:\n            try:\n                deleted=client.delete' in backup
    assert "Manifest SHA-256 mismatch" in restore
    assert "stream.read(1024 * 1024)" in restore
    assert "snapshot.read_bytes()" not in restore
    assert 'if not collection_present:' in restore
    assert "Backup marks Qdrant collection present but its snapshot is missing" in restore



def test_postgres_password_is_url_encoded_for_sqlalchemy_connections():
    from sqlalchemy.engine import make_url

    from backend.core.config import Settings

    configured = Settings(
        _env_file=None,
        database_url="postgresql+psycopg://fallback@localhost/fallback",
        jwt_secret_key="test-secret",
        postgres_host="postgres",
        postgres_port=5432,
        postgres_user="nexora",
        postgres_password="p@ss:/#word",
        postgres_db="nexora",
    )

    parsed = make_url(configured.resolved_database_url)
    assert parsed.username == "nexora"
    assert parsed.password == "p@ss:/#word"
    assert parsed.host == "postgres"
    assert parsed.database == "nexora"
