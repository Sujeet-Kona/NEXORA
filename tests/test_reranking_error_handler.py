from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.core.exception_handlers import register_exception_handlers
from backend.core.exceptions import RerankingError


def test_reranking_error_returns_sanitized_service_unavailable_response():
    app = FastAPI()
    register_exception_handlers(app)

    @app.get("/rerank")
    def rerank():
        raise RerankingError("internal model path /private/cache")

    response = TestClient(app).get("/rerank")

    assert response.status_code == 503
    assert response.json() == {
        "detail": "Retrieval reranking temporarily unavailable"
    }
