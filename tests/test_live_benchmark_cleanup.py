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
    def __init__(
        self,
        model,
        deleted_models,
        updated_models,
        update_values,
        rows,
    ):
        self.model = model
        self.deleted_models = deleted_models
        self.updated_models = updated_models
        self.update_values = update_values
        self.rows = rows

    def join(self, *args, **kwargs):
        return self

    def filter(self, *args, **kwargs):
        return self

    def order_by(self, *args, **kwargs):
        return self

    def limit(self, *args, **kwargs):
        return self

    def all(self):
        return self.rows

    def count(self):
        return 0

    def delete(self, **kwargs):
        self.deleted_models.append(self.model)
        return 0

    def update(self, values, **kwargs):
        self.updated_models.append(self.model)
        self.update_values.append(values)
        return 0


class EmptyDB:
    def __init__(self):
        self.deleted_models = []
        self.updated_models = []
        self.update_values = []
        self.committed = False
        self.document = SimpleNamespace(
            id=17,
            storage_key="organizations/17/17/sample.pdf",
        )

    def query(self, *entities):
        model = entities[0] if len(entities) == 1 else entities
        if model is Document:
            rows = [self.document]
        elif (
            len(entities) == 2
            and entities[0] is DocumentProcessingGeneration.document_id
            and entities[1] is DocumentProcessingGeneration.id
        ):
            rows = [
                SimpleNamespace(
                    document_id=17,
                    id="generation-17",
                )
            ]
        elif (
            len(entities) == 2
            and entities[0] is DocumentGenerationWriteIntent.document_id
            and entities[1] is DocumentGenerationWriteIntent.generation_id
        ):
            rows = [
                SimpleNamespace(
                    document_id=17,
                    generation_id="generation-17",
                ),
                SimpleNamespace(
                    document_id=18,
                    generation_id="orphan-generation",
                ),
            ]
        elif model is DocumentCleanupJob.id:
            rows = [
                SimpleNamespace(id="cleanup-17"),
                SimpleNamespace(id="cleanup-18"),
            ]
        else:
            rows = []
        return EmptyQuery(
            model,
            self.deleted_models,
            self.updated_models,
            self.update_values,
            rows,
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
    cleanup_jobs = []
    processed_jobs = []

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
        "process_document_cleanup_job",
        lambda db, job_id, qdrant_repository, storage: processed_jobs.append(
            job_id
        ),
    )
    monkeypatch.setattr(
        benchmark,
        "enqueue_document_cleanup_job",
        lambda db, document_id, organization_id, generation_ids, storage_key: (
            cleanup_jobs.append(
                (document_id, organization_id, generation_ids, storage_key)
            )
        ),
    )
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
    assert cleanup_jobs == [
        (
            17,
            17,
            ["generation-17"],
            "organizations/17/17/sample.pdf",
        ),
        (18, 17, ["orphan-generation"], None),
    ]
    assert processed_jobs == ["cleanup-17", "cleanup-18"]
    assert Document in db.updated_models
    assert DocumentProcessingGeneration in db.updated_models
    assert db.update_values[0][Document.status] == "failed"
    assert db.update_values[0][Document.processing_attempt_id] is None
    assert db.update_values[0][Document.processing_lease_expires_at] is None
    assert db.update_values[0][Document.active_generation_id] is None
    assert db.update_values[1][DocumentProcessingGeneration.status] == "retired"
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
