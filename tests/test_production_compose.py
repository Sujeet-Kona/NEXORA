from pathlib import Path


def test_production_compose_is_project_scoped_and_keeps_databases_private():
    compose = (
        Path(__file__).resolve().parents[1] / "docker-compose.prod.yml"
    ).read_text(encoding="utf-8")

    assert "container_name:" not in compose
    assert '"${API_BIND_ADDRESS:-127.0.0.1}:${API_PORT:-8000}:8000"' in compose
    assert compose.count("    ports:") == 1
