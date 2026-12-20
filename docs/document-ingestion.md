# Document Ingestion

This document explains what happens from the moment a file is uploaded until it
is searchable, and — just as important — what NEXORA does **not** support.

## Supported formats (and only these)

NEXORA extracts text from exactly two formats:

- **PDF** (`.pdf`, `application/pdf`) — via `pymupdf`. Text is extracted
  **per page**, and page numbers start at 1.
- **DOCX** (`.docx`, the Office Open XML word-processing MIME type) — via
  `python-docx`. Both **paragraphs and tables** are read; table cells are joined
  with `" | "`. A DOCX is treated as a single logical page (page 1).

Anything else raises `DocumentExtractionError("Unsupported document format")`.

### Explicitly NOT supported

- **No OCR.** Scanned PDFs or image-only documents yield no text.
- **No image understanding.** Images inside documents are ignored.
- **No table extraction from PDFs.** Only DOCX tables are parsed; PDF tables are
  read as plain text flow, not as structured rows/columns.
- **No plain `.txt`, `.md`, `.xlsx`, `.pptx`, `.csv`, or `.html`** ingestion.

Do not describe NEXORA as supporting OCR, images, or PDF tables — the code does
not.

## Upload validation

`POST /api/v1/organizations/{id}/documents/upload` (multipart) validates before
accepting a file (`_validate_upload` / `_read_upload` in
`document_service.py`):

1. **Filename** must be non-empty.
2. **Content** must be non-empty.
3. **Size** must be ≤ `MAX_UPLOAD_SIZE_BYTES` (default 10 MiB). The body is read
   in 1 MB chunks and rejected as soon as it exceeds the limit, so a huge upload
   is not buffered into memory.
4. **Content type** must be in the allowlist (`application/pdf` or the DOCX MIME
   type).
5. **Magic bytes** must match the declared type: a PDF must start with `%PDF-`, a
   DOCX must start with `PK` (the ZIP signature). This stops a file with a
   spoofed extension/MIME type.

Validation failures return **400** (`InvalidDocumentUploadError`).

There is also a metadata-only `POST /organizations/{id}/documents` that creates
a `documents` row without a file (status `pending`).

## Storage

Uploaded bytes are written under `STORAGE_PATH` (default `storage/`) using a
storage key. The local storage backend confines every path **within** the base
directory (`_resolve_within_base` + `is_relative_to`), so a crafted filename
cannot traverse outside (`../../etc/...` is blocked).

## Processing pipeline (background)

Upload is accepted with document status **`pending`** and scheduled as a FastAPI
background task. The API worker (`process_document_background`) attempts stale
processing recovery for that document, then calls
`process_document_generation` — the generation-based processor, not the legacy
`process_document` path.

The generation processor:

1. **Claims** the document with a processing attempt token and expiring lease.
   Stale or unclaimable documents are skipped.
2. **Reads and extracts** the stored file with `extract_document`, then chunks
   extracted text with `split_document`.
3. **Creates a staging generation** and writes generation-scoped chunk records
   into Postgres. The previous active generation is not overwritten by staging.
4. **Embeds and upserts in batches**. The lease is renewed before embedding and
   Qdrant upsert batches. Vector point IDs are deterministic for the generation
   and chunk index; payloads include tenant, document, generation, chunk, and
   version scope.
5. **Checks readiness** by comparing staged SQL chunk indexes against the
   generation's Qdrant chunk indexes. Vector-store errors fail readiness closed.
6. **Promotes conditionally** while the processing attempt still owns the lease.
   The active-generation pointer, document READY status, and extraction stats
   are updated in SQL. The previous active generation is retired in SQL and
   becomes eligible for durable cleanup reconciliation; its vectors are not
   deleted as part of the promotion transaction.

The SQL active-generation pointer is what retrieval uses to select content.
During replacement processing or after a failed replacement, the previous active
generation may remain searchable. This is an intentional availability behavior.

PostgreSQL, Qdrant, and local storage do not share a distributed transaction.
NEXORA records Qdrant write intents before generation upserts, persists deletion
tombstones and cleanup jobs in SQL, and retries scoped cleanup through a
startup/periodic reconciler. This is a bounded protocol tied to the configured
Qdrant request timeout plus grace period, not an absolute fence against
arbitrarily delayed server-side writes. Cleanup is eventually consistent.

### Failure handling

The generation processor catches processing errors, logs them, attempts to
retire the candidate generation while ownership is valid, and finalizes the
document as **`failed`** only if the attempt still owns the document. The
active-generation pointer is not switched on failed processing. The processor
returns a failure result rather than re-raising the caught exception.

`failure_reason` is deliberately generic (it is returned by the API and must
not leak internals):

- `EmptyDocumentTextError` → "Document contains no extractable text"
- `DocumentExtractionError` → "Document text extraction failed"
- anything else → "Document processing failed"

## Chunking

`document_chunking.py` uses `RecursiveCharacterTextSplitter` with:

- **chunk size 3000** characters,
- **overlap 400** characters,
- separators `["\n\n", "\n", ". ", " ", ""]` (paragraph → line → sentence →
  word → character).

Each chunk keeps **page provenance**: `split_document` maps character offsets
back to source pages and returns a `ChunkSpan(text, page_start, page_end)`. For
DOCX (single logical page) both are 1. Chunks that cannot be mapped to a page
are logged as a warning.

Page provenance is what lets citations show a page range in query responses.

## Embedding and indexing

### API generation path

The generation processor embeds staged chunks in batches of
`EMBEDDING_BATCH_SIZE` (32) with BGE-M3 and validates that the returned
vector count matches the batch. Generation vectors are upserted in batches of
`QDRANT_UPSERT_BATCH_SIZE` (32) using generation-specific point IDs and tenant /
document / generation / chunk / version payload scope. Promotion is gated on SQL
and Qdrant chunk-index parity. The generation path retains the prior active
index until promotion, but external writes and cleanup are not transactionally
fenced.

### Legacy benchmark/evaluation path

`index_document_chunks` (`document_indexing_service.py`) remains for the legacy
`process_document` processor used by benchmark/evaluation scripts. It:

1. Loads the document and its legacy SQL chunks.
2. Deletes document-wide legacy Qdrant vectors before re-indexing.
3. Embeds chunks in batches and validates vector dimensions.
4. Upserts legacy points using Postgres chunk IDs and legacy payload fields.

If there are no chunks, this path returns 0 **after deleting existing document
vectors**. The legacy processor is not the API background worker. It has no
attempt lease or external-write fence. Recovery now reclaims only documents
with an explicitly expired lease, so lease-less legacy `PROCESSING` rows are
not automatically reset based on `updated_at`; they require explicit
administrative recovery after a crash. The legacy claim guard refuses documents
with generation history or active-generation metadata. This avoids automatic
recovery overlapping a still-running legacy indexer, but does not add fencing
to its external Qdrant writes.

## Versioning and re-indexing

Replacing document content (`/versions`, admin/owner) saves the new file,
commits the new file metadata/version together with durable cleanup jobs for
legacy vectors and the superseded file, and sets the document status to `pending`.
Active-generation artifacts and the active pointer are preserved, so retrieval
may continue serving the previous generation while the replacement is processing
or has failed. Legacy-vector cleanup is count-verified and superseded-file cleanup
is retryable; failures do not roll back the committed replacement or discard its
cleanup scope.

## BM25 index

The lexical (BM25) index is built **lazily per organization** from that
organization's chunk text and cached in memory (`bm25_service.py`, guarded by an
`RLock`). It is invalidated whenever chunks change (upload, version replace,
delete). The tokenizer lowercases text and splits on `\w+` (word characters),
and chunks with zero query-term overlap are filtered out of results.


## Resource limits

The synchronous ingestion path enforces these safety ceilings:

- Upload size: 10 MiB by default (MAX_UPLOAD_SIZE_BYTES).
- PDF page count: 500 pages maximum.
- DOCX ZIP entries: 2,000 maximum.
- DOCX total uncompressed archive size: 50 MiB maximum.
- DOCX per-entry compression ratio: 100:1 maximum.
- Extracted text: 1,000,000 characters maximum.
- Generated chunks: 10,000 maximum.
- Document processing concurrency: one active job per API process; deferred
  jobs remain pending for the database dispatcher when capacity frees.

These are protective limits for the current small-VM deployment target, not
claims of arbitrary document-size support. OCR for scanned PDFs remains
unsupported.
