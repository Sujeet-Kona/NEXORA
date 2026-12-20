from types import SimpleNamespace

from backend.db.models import (
    AuditLog,
    Document,
    DocumentChunk,
    DocumentCleanupJob,
    DocumentGenerationChunk,
    DocumentGenerationWriteIntent,
    DocumentProcessingGeneration,
    Organization,
    OrganizationMembership,
    User,
)
from backend.evaluation import benchmark


class EmptyQuery:
    def __init__(self, model, deleted_models, updated_models):
        self.model = model
        self.deleted_models = deleted_models
        self.updated_models = updated_models

    def join(self, *args, **kwargs):
        return self

    def filter(self, *args, **kwargs):
        return self

    def order_by(self, *args, **kwargs):
        return self

    def limit(self, *args, **kwargs):
        return self

    def all(self):
        return []

    def count(self):
        return 0

    def delete(self, **kwargs):
        self.deleted_models.append(self.model)
        return 0

    def update(self, values, **kwargs):
        self.updated_models.append(self.model)
        return 0


class EmptyDB:
    def __init__(self):
        self.deleted_models = []
        self.updated_models = []
        self.committed = False

    def query(self, model):
        return EmptyQuery(
            model,
            self.deleted_models,
            self.updated_models,
        )

    def expire_all(self):
        return None

    def commit(self):
        self.committed = True


def test_live_benchmark_cleanup_removes_generation_artifacts_and_scoped_rows(
    monkeypatch,
    tmp_path,
):
    db = EmptyDB()
    deleted_points = []
    invalidated = []

    class FakeQdrant:
        def __init__(self):
            self.client = self

        def ensure_collection(self):
            return None

        def delete_document_chunks(self, document_id, organization_id):
            deleted_points.append((document_id, organization_id))

        def count(self, **kwargs):
            return SimpleNamespace(count=0)

    class FakeStorage:
        base_path = tmp_path

        def delete(self, storage_key):
            return None

    monkeypatch.setattr(
        benchmark,
        "invalidate_bm25_index",
        lambda organization_id: invalidated.append(("bm25", organization_id)),
    )
    monkeypatch.setattr(
        benchmark,
        "invalidate_query_vocabulary",
        lambda organization_id: invalidated.append(("vocabulary", organization_id)),
    )

    benchmark.cleanup_live_corpus(
        db=db,
        qdrant_repository=FakeQdrant(),
        storage=FakeStorage(),
        organization_id=17,
        user_id=9,
    )

    assert db.committed is True
    assert Document in db.updated_models
    assert deleted_points == []
    assert DocumentGenerationChunk in db.deleted_models
    assert DocumentProcessingGeneration in db.deleted_models
    assert DocumentGenerationWriteIntent in db.deleted_models
    assert DocumentCleanupJob in db.deleted_models
    assert AuditLog in db.deleted_models
    assert DocumentChunk in db.deleted_models
    assert Document in db.deleted_models
    assert OrganizationMembership in db.deleted_models
    assert Organization in db.deleted_models
    assert User in db.deleted_models
    assert invalidated == [("bm25", 17), ("vocabulary", 17)]
