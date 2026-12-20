"""Retrieval quality benchmark.

Offline mode (default) benchmarks BM25 over the labeled corpus without a
database or vector store, comparing the pre-Phase-10 BM25 behavior
(whitespace tokenizer, zero-score chunks kept) with the current one.

Live mode (--live) seeds a fresh organization in Postgres and Qdrant
through the production document pipeline (extraction, chunking, bge-m3
embeddings, Qdrant indexing), then compares BM25, dense, RRF-fused
hybrid, and the full hybrid pipeline (cross-encoder rerank) on the same
labeled cases. All seeded data is removed afterwards.

Usage:
    .venv/bin/python -m backend.evaluation.benchmark
    .venv/bin/python -m backend.evaluation.benchmark --live
"""

import argparse
import shutil
import time
from datetime import datetime, timezone
from uuid import uuid4

from qdrant_client import models
from rank_bm25 import BM25Okapi
from sqlalchemy import or_

from backend.core.config import settings
from backend.db.database import SessionLocal
from backend.db.models import (
    AuditLog,
    Document,
    DocumentChunk,
    DocumentCleanupJob,
    DocumentGenerationChunk,
    DocumentGenerationWriteIntent,
    DocumentProcessingGeneration,
    DocumentStatus,
    Organization,
    User,
)
from backend.evaluation.dataset import (
    BENCHMARK_DATA_DIR,
    DOCX_CONTENT_TYPE,
    PDF_CONTENT_TYPE,
    build_corpus_chunks,
    ground_truth_chunk_ids,
    load_cases,
)
from backend.evaluation.metrics import (
    ndcg_at_k,
    precision_at_k,
    recall_at_k,
    reciprocal_rank,
)
from backend.repositories.document_generation_repository import (
    get_active_generation_chunks,
)
from backend.repositories.document_lifecycle_repository import (
    enqueue_document_cleanup_job,
    process_document_cleanup_job,
)
from backend.repositories.document_repository import (
    create_document_pending,
    finalize_document_upload,
)
from backend.repositories.qdrant_repository import QdrantRepository
from backend.repositories.user_repository import create_user
from backend.services.bm25_service import (
    BM25Index,
    invalidate_bm25_index,
)
from backend.services.document_generation_processing_service import (
    process_document_generation,
)
from backend.services.embedding_service import EmbeddingService
from backend.services.hybrid_retrieval_service import (
    _rrf_fuse,
    get_reranker,
    hybrid_retrieve_chunks,
)
from backend.services.query_normalization_service import (
    invalidate_query_vocabulary,
    normalize_query_for_tenant,
)
from backend.services.organization_service import (
    create_organization_service,
)
from backend.services.retrievers import (
    ActiveGenerationDenseRetriever,
    ActiveGenerationLexicalRetriever,
)
from backend.services.storage import LocalStorage

K = 10


def evaluate_config(
    name: str,
    rankings: list[list[int]],
    ground_truths: list[set[int]],
) -> dict:
    case_count = len(ground_truths)

    return {
        "name": name,
        "recall_1": sum(
            recall_at_k(gt, ranking, 1)
            for gt, ranking in zip(ground_truths, rankings)
        )
        / case_count,
        "recall_5": sum(
            recall_at_k(gt, ranking, 5)
            for gt, ranking in zip(ground_truths, rankings)
        )
        / case_count,
        "recall_10": sum(
            recall_at_k(gt, ranking, 10)
            for gt, ranking in zip(ground_truths, rankings)
        )
        / case_count,
        "precision_10": sum(
            precision_at_k(gt, ranking, 10)
            for gt, ranking in zip(ground_truths, rankings)
        )
        / case_count,
        "ndcg_10": sum(
            ndcg_at_k(gt, ranking, 10)
            for gt, ranking in zip(ground_truths, rankings)
        )
        / case_count,
        "mrr": sum(
            reciprocal_rank(gt, ranking)
            for gt, ranking in zip(ground_truths, rankings)
        )
        / case_count,
    }


def print_summary(results: list[dict]) -> None:
    print("=" * 78)
    print(
        f"{'config':<14}"
        f"{'Recall@1':>10}"
        f"{'Recall@5':>10}"
        f"{'Recall@10':>11}"
        f"{'Prec@10':>9}"
        f"{'nDCG@10':>9}"
        f"{'MRR':>8}"
    )

    for result in results:
        print(
            f"{result['name']:<14}"
            f"{result['recall_1']:>10.4f}"
            f"{result['recall_5']:>10.4f}"
            f"{result['recall_10']:>11.4f}"
            f"{result['precision_10']:>9.4f}"
            f"{result['ndcg_10']:>9.4f}"
            f"{result['mrr']:>8.4f}"
        )


def _legacy_tokenize(text: str) -> list[str]:
    return text.lower().split()


def run_offline() -> None:
    cases = load_cases()
    chunks = build_corpus_chunks()

    print("Corpus documents:", len({
        chunk.document_name for chunk in chunks
    }))
    print("Corpus chunks:", len(chunks))
    print("Evaluation questions:", len(cases))

    index = BM25Index(chunks)
    legacy = BM25Okapi(
        [_legacy_tokenize(chunk.text) for chunk in chunks]
    )

    ground_truths: list[set[int]] = []
    legacy_rankings: list[list[int]] = []
    bm25_rankings: list[list[int]] = []

    for case in cases:
        relevant = ground_truth_chunk_ids(chunks, case)

        if not relevant:
            raise RuntimeError(
                "Ground truth not found for: "
                + case.question
            )

        legacy_scores = legacy.get_scores(
            _legacy_tokenize(case.question)
        )

        legacy_ranked = sorted(
            zip(chunks, legacy_scores),
            key=lambda item: float(item[1]),
            reverse=True,
        )

        legacy_rankings.append(
            [
                chunk.id
                for chunk, _ in legacy_ranked[:K]
            ]
        )

        bm25_rankings.append(
            [
                chunk.id
                for chunk, _ in index.search(
                    query=case.question,
                    limit=K,
                )
            ]
        )

        ground_truths.append(relevant)

        print("=" * 78)
        print("Question:", case.question)
        print("Relevant chunk IDs:", sorted(relevant))
        print("Legacy BM25 top-10:", legacy_rankings[-1])
        print("BM25 top-10:", bm25_rankings[-1])

    print_summary(
        [
            evaluate_config(
                "bm25_legacy",
                legacy_rankings,
                ground_truths,
            ),
            evaluate_config(
                "bm25",
                bm25_rankings,
                ground_truths,
            ),
        ]
    )



def run_overlap_sweep() -> None:
    """Compare BM25 retrieval across overlap settings on the same corpus.

    Chunk size, documents, questions, tokenizer, and retrieval depth remain
    fixed. This is an offline BM25 experiment; it does not claim to measure
    dense, reranked, or end-to-end answer quality.
    """
    cases = load_cases()
    chunk_size = 3000
    overlap_values = (0, 150, 300, 400, 600)
    results = []

    print("Chunk size:", chunk_size)
    print("Questions:", len(cases))
    print("Overlap settings:", ", ".join(map(str, overlap_values)))

    for overlap in overlap_values:
        chunks = build_corpus_chunks(
            chunk_size=chunk_size,
            chunk_overlap=overlap,
        )
        ground_truths = []
        rankings = []

        for case in cases:
            relevant = ground_truth_chunk_ids(chunks, case)
            if not relevant:
                raise RuntimeError(
                    "Ground truth not found with "
                    f"chunk_overlap={overlap}: {case.question}"
                )

            ground_truths.append(relevant)

        index = BM25Index(chunks)
        rankings = [
            [
                chunk.id
                for chunk, _score in index.search(
                    query=case.question,
                    limit=K,
                )
            ]
            for case in cases
        ]
        result = evaluate_config(
            f"overlap_{overlap}",
            rankings,
            ground_truths,
        )
        result["chunk_count"] = len(chunks)
        results.append(result)

    print("=" * 90)
    print(
        f"{'overlap':<12}{'chunks':>10}"
        f"{'Recall@1':>12}{'Recall@5':>12}"
        f"{'Recall@10':>12}{'Prec@10':>12}"
        f"{'nDCG@10':>12}{'MRR':>10}"
    )
    for result in results:
        overlap = result["name"].removeprefix("overlap_")
        print(
            f"{overlap:<12}{result['chunk_count']:>10}"
            f"{result['recall_1']:>12.4f}"
            f"{result['recall_5']:>12.4f}"
            f"{result['recall_10']:>12.4f}"
            f"{result['precision_10']:>12.4f}"
            f"{result['ndcg_10']:>12.4f}"
            f"{result['mrr']:>10.4f}"
        )


def seed_live_corpus(
    db,
    storage: LocalStorage,
    embedding_service: EmbeddingService,
    qdrant_repository: QdrantRepository,
    organization_id: int,
    user_id: int,
) -> None:
    corpus_paths = [
        *sorted(BENCHMARK_DATA_DIR.glob("*.docx")),
        *sorted(BENCHMARK_DATA_DIR.glob("*.pdf")),
    ]

    for path in corpus_paths:
        content = path.read_bytes()
        content_type = (
            DOCX_CONTENT_TYPE
            if path.suffix.lower() == ".docx"
            else PDF_CONTENT_TYPE
        )

        document = create_document_pending(
            db=db,
            organization_id=organization_id,
            uploaded_by=user_id,
            name=path.name,
        )

        storage_key = storage.save(
            organization_id,
            document.id,
            path.name,
            content,
        )

        finalize_document_upload(
            db=db,
            document=document,
            storage_key=storage_key,
            file_size=len(content),
            content_type=content_type,
        )

        processed = process_document_generation(
            db=db,
            document_id=document.id,
            embedding_service=embedding_service,
            qdrant_repository=qdrant_repository,
        )

        db.refresh(document)
        status = getattr(document.status, "value", document.status)
        if not processed or status != "READY":
            raise RuntimeError(
                f"Generation-managed ingestion failed for {path.name}: {status}"
            )

        print(
            "Processed:",
            path.name,
            "document_id=" + str(document.id),
            "active_generation_id=" + str(document.active_generation_id),
            "status=" + str(status),
        )


def cleanup_live_corpus(
    db,
    qdrant_repository: QdrantRepository,
    storage: LocalStorage,
    organization_id: int,
    user_id: int,
) -> None:
    # Fence any benchmark worker before queuing durable document cleanup.
    # Clearing the attempt token and lease makes later claims/renewals/upserts
    # fail their SQL ownership checks. Retiring every generation prevents a
    # stale worker from registering another Qdrant write intent.
    db.query(Document).filter(
        Document.organization_id == organization_id,
    ).update(
        {
            Document.status: DocumentStatus.FAILED,
            Document.failure_reason: "Benchmark cleanup in progress",
            Document.processing_attempt_id: None,
            Document.processing_lease_expires_at: None,
            Document.active_generation_id: None,
        },
        synchronize_session=False,
    )
    db.query(DocumentProcessingGeneration).filter(
        DocumentProcessingGeneration.organization_id == organization_id,
    ).update(
        {
            DocumentProcessingGeneration.status: "retired",
        },
        synchronize_session=False,
    )
    db.commit()
    db.expire_all()

    # The document cleanup tombstone owns all generations and the file key.
    # Its worker waits for write intents, verifies Qdrant deletion, and removes
    # storage; failures remain retryable instead of losing cleanup intent.
    generation_ids_by_document: dict[int, set[str]] = {}
    generation_rows = (
        db.query(
            DocumentProcessingGeneration.document_id,
            DocumentProcessingGeneration.id,
        )
        .filter(
            DocumentProcessingGeneration.organization_id == organization_id,
        )
        .all()
    )
    for row in generation_rows:
        generation_ids_by_document.setdefault(row.document_id, set()).add(
            row.id
        )

    write_intent_rows = (
        db.query(
            DocumentGenerationWriteIntent.document_id,
            DocumentGenerationWriteIntent.generation_id,
        )
        .filter(
            DocumentGenerationWriteIntent.organization_id == organization_id,
        )
        .all()
    )
    for row in write_intent_rows:
        generation_ids_by_document.setdefault(row.document_id, set()).add(
            row.generation_id
        )

    documents = (
        db.query(Document)
        .filter(Document.organization_id == organization_id)
        .all()
    )
    for document in documents:
        enqueue_document_cleanup_job(
            db,
            document.id,
            organization_id,
            sorted(generation_ids_by_document.pop(document.id, set())),
            document.storage_key,
        )

    # Preserve cleanup coverage for write intents whose document row was
    # already removed by an interrupted deletion.
    for document_id, generation_ids in generation_ids_by_document.items():
        enqueue_document_cleanup_job(
            db,
            document_id,
            organization_id,
            sorted(generation_ids),
            None,
        )
    db.commit()

    cleanup_deadline = time.monotonic() + max(
        60,
        settings.qdrant_request_timeout_seconds
        + settings.qdrant_write_grace_seconds
        + 30,
    )
    while True:
        db.expire_all()
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        due_job_ids = [
            row.id
            for row in (
                db.query(DocumentCleanupJob.id)
                .filter(
                    DocumentCleanupJob.organization_id == organization_id,
                    DocumentCleanupJob.status != "completed",
                    DocumentCleanupJob.next_attempt_at <= now,
                    (
                        DocumentCleanupJob.lease_expires_at.is_(None)
                        | (DocumentCleanupJob.lease_expires_at <= now)
                    ),
                )
                .order_by(
                    DocumentCleanupJob.next_attempt_at.asc(),
                    DocumentCleanupJob.created_at.asc(),
                )
                .limit(100)
                .all()
            )
        ]
        for job_id in due_job_ids:
            process_document_cleanup_job(
                db,
                job_id,
                qdrant_repository,
                storage,
            )

        db.expire_all()
        pending_jobs = (
            db.query(DocumentCleanupJob)
            .filter(
                DocumentCleanupJob.organization_id == organization_id,
                DocumentCleanupJob.status != "completed",
            )
            .count()
        )
        active_write_intents = (
            db.query(DocumentGenerationWriteIntent)
            .filter(
                DocumentGenerationWriteIntent.organization_id
                == organization_id,
                DocumentGenerationWriteIntent.status == "in_flight",
                DocumentGenerationWriteIntent.expires_at > now,
            )
            .count()
        )
        active_processing_leases = (
            db.query(Document)
            .filter(
                Document.organization_id == organization_id,
                Document.processing_lease_expires_at > now,
            )
            .count()
        )
        if (
            pending_jobs == 0
            and active_write_intents == 0
            and active_processing_leases == 0
        ):
            break
        if time.monotonic() >= cleanup_deadline:
            raise RuntimeError(
                "Benchmark cleanup is blocked by pending generation cleanup "
                "jobs, processing leases, or active Qdrant write intents; "
                "durable recovery state has been preserved."
            )
        time.sleep(0.5)

    qdrant_repository.ensure_collection()
    invalidate_bm25_index(organization_id)
    invalidate_query_vocabulary(organization_id)

    organization_storage = (
        storage.base_path / "organizations" / str(organization_id)
    )
    shutil.rmtree(organization_storage, ignore_errors=True)

    leftover_documents = (
        db.query(Document)
        .filter(Document.organization_id == organization_id)
        .count()
    )
    leftover_legacy_chunks = (
        db.query(DocumentChunk)
        .filter(DocumentChunk.organization_id == organization_id)
        .count()
    )
    leftover_generation_chunks = (
        db.query(DocumentGenerationChunk)
        .filter(DocumentGenerationChunk.organization_id == organization_id)
        .count()
    )
    leftover_generations = (
        db.query(DocumentProcessingGeneration)
        .filter(DocumentProcessingGeneration.organization_id == organization_id)
        .count()
    )
    leftover_write_intents = (
        db.query(DocumentGenerationWriteIntent)
        .filter(DocumentGenerationWriteIntent.organization_id == organization_id)
        .count()
    )
    leftover_cleanup_jobs = (
        db.query(DocumentCleanupJob)
        .filter(DocumentCleanupJob.organization_id == organization_id)
        .count()
    )
    leftover_audit_logs = (
        db.query(AuditLog)
        .filter(
            or_(
                AuditLog.organization_id == organization_id,
                AuditLog.actor_user_id == user_id,
            ),
        )
        .count()
    )
    leftover_organizations = (
        db.query(Organization)
        .filter(Organization.id == organization_id)
        .count()
    )
    leftover_users = db.query(User).filter(User.id == user_id).count()
    qdrant_points = qdrant_repository.client.count(
        collection_name=settings.qdrant_collection,
        count_filter=models.Filter(
            must=[
                models.FieldCondition(
                    key="organization_id",
                    match=models.MatchValue(value=organization_id),
                ),
            ],
        ),
        exact=True,
    ).count

    leftovers = {
        "documents": leftover_documents,
        "legacy chunks": leftover_legacy_chunks,
        "generation chunks": leftover_generation_chunks,
        "generations": leftover_generations,
        "write intents": leftover_write_intents,
        "cleanup jobs": leftover_cleanup_jobs,
        "audit logs": leftover_audit_logs,
        "organizations": leftover_organizations,
        "users": leftover_users,
        "Qdrant points": qdrant_points,
        "organization storage directory": int(organization_storage.exists()),
    }

    print("=" * 78)
    print("Cleanup proof:")
    for name, count in leftovers.items():
        print(f"  leftover {name}: {count}")

    if any(leftovers.values()):
        raise RuntimeError(
            "Benchmark cleanup verification failed; temporary data remains."
        )

def run_live() -> None:
    cases = load_cases()
    db = SessionLocal()
    embedding_service = None
    qdrant_repository = None
    storage = None
    organization_id = None
    user_id = None

    try:
        embedding_service = EmbeddingService()
        qdrant_repository = QdrantRepository()
        storage = LocalStorage(settings.storage_path)

        user = create_user(
            db=db,
            email=(
                "retrieval-benchmark-"
                + uuid4().hex[:8]
                + "@example.com"
            ),
            full_name="Retrieval Benchmark",
        )
        user_id = user.id

        organization = create_organization_service(
            db=db,
            name="Retrieval Benchmark Company",
            user_id=user_id,
        )
        organization_id = organization.id
        print("Organization ID:", organization_id)

        seed_live_corpus(
            db=db,
            storage=storage,
            embedding_service=embedding_service,
            qdrant_repository=qdrant_repository,
            organization_id=organization_id,
            user_id=user_id,
        )

        documents = (
            db.query(Document)
            .filter(Document.organization_id == organization_id)
            .all()
        )
        document_names = {
            document.id: document.name
            for document in documents
        }
        chunks = get_active_generation_chunks(
            db=db,
            organization_id=organization_id,
        )
        if not documents or not chunks:
            raise RuntimeError(
                "Generation-managed benchmark corpus produced no active chunks."
            )

        print("=" * 78)
        print("Benchmark documents:", len(documents))
        print("Active-generation chunks:", len(chunks))
        print("Evaluation questions:", len(cases))

        dense_retriever = ActiveGenerationDenseRetriever(
            embedding_service,
            qdrant_repository,
            limit=K,
        )
        lexical_retriever = ActiveGenerationLexicalRetriever(limit=K)

        try:
            get_reranker()
            reranker_available = True
        except Exception as exc:
            reranker_available = False
            print(
                "Cross-encoder reranker unavailable, "
                "skipping hybrid_full:",
                type(exc).__name__,
            )

        ground_truths: list[set[int]] = []
        rankings_by_config: dict[str, list[list[int]]] = {
            "bm25": [],
            "dense": [],
            "hybrid_rrf": [],
            "hybrid_full": [],
        }

        corpus_chunks = [
            type(
                "LiveCorpusChunk",
                (),
                {
                    "id": str(chunk.id),
                    "document_name": document_names.get(chunk.document_id),
                    "text": chunk.text,
                },
            )()
            for chunk in chunks
        ]

        for case in cases:
            relevant = {
                int(chunk_id)
                for chunk_id in ground_truth_chunk_ids(
                    corpus_chunks,
                    case,
                )
            }
            if not relevant:
                raise RuntimeError(
                    "Ground truth not found for: " + case.question
                )

            retrieval_question = normalize_query_for_tenant(
                db=db,
                organization_id=organization_id,
                query=case.question,
            )
            dense = dense_retriever.retrieve(
                db=db,
                organization_id=organization_id,
                query=retrieval_question,
                active_chunks=chunks,
            )
            lexical = lexical_retriever.retrieve(
                db=db,
                organization_id=organization_id,
                query=retrieval_question,
                active_chunks=chunks,
            )

            dense_ids = [chunk.chunk_id for chunk in dense]
            lexical_ids = [chunk.chunk_id for chunk in lexical]
            fused_ids = [
                candidate.chunk.chunk_id
                for candidate in _rrf_fuse([dense, lexical])[:K]
            ]

            ground_truths.append(relevant)
            rankings_by_config["bm25"].append(lexical_ids)
            rankings_by_config["dense"].append(dense_ids)
            rankings_by_config["hybrid_rrf"].append(fused_ids)

            if reranker_available:
                hybrid = hybrid_retrieve_chunks(
                    db=db,
                    organization_id=organization_id,
                    query=retrieval_question,
                    embedding_service=embedding_service,
                    qdrant_repository=qdrant_repository,
                    rerank_limit=K,
                    final_limit=K,
                    use_active_generations=True,
                )
                rankings_by_config["hybrid_full"].append(
                    [chunk.chunk_id for chunk in hybrid]
                )

            print("=" * 78)
            print("Question:", case.question)
            print("Retrieval question:", retrieval_question)
            print("Relevant chunk IDs:", sorted(relevant))
            print("BM25 top-10:", lexical_ids)
            print("Dense top-10:", dense_ids)
            print("Hybrid RRF top-10:", fused_ids)
            if reranker_available:
                print(
                    "Hybrid full top-10:",
                    rankings_by_config["hybrid_full"][-1],
                )

        print_summary(
            [
                evaluate_config(name, rankings, ground_truths)
                for name, rankings in rankings_by_config.items()
                if rankings
            ]
        )

    finally:
        try:
            if organization_id is not None:
                if qdrant_repository is None or storage is None:
                    raise RuntimeError(
                        "Benchmark resources were not initialized for cleanup."
                    )
                cleanup_live_corpus(
                    db=db,
                    qdrant_repository=qdrant_repository,
                    storage=storage,
                    organization_id=organization_id,
                    user_id=user_id,
                )
            elif user_id is not None:
                db.query(AuditLog).filter(
                    AuditLog.actor_user_id == user_id,
                ).delete(synchronize_session=False)
                db.query(User).filter(User.id == user_id).delete(
                    synchronize_session=False,
                )
                db.commit()
        finally:
            db.close()

def main() -> None:
    parser = argparse.ArgumentParser(
        description="NEXORA retrieval quality benchmark",
    )

    parser.add_argument(
        "--live",
        action="store_true",
        help=(
            "Seed a fresh organization through the "
            "production pipeline and benchmark against "
            "Postgres and Qdrant"
        ),
    )

    parser.add_argument(
        "--overlap-sweep",
        action="store_true",
        help=(
            "Compare BM25 retrieval across fixed chunk-overlap settings "
            "on the offline benchmark corpus"
        ),
    )

    args = parser.parse_args()
    if args.live and args.overlap_sweep:
        parser.error("--live and --overlap-sweep cannot be combined")

    if args.live:
        run_live()
    elif args.overlap_sweep:
        run_overlap_sweep()
    else:
        run_offline()


if __name__ == "__main__":
    main()
