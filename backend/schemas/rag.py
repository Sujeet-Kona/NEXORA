from pydantic import BaseModel, Field, field_validator


class RAGQueryRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    document_ids: list[int] | None = Field(default=None, min_length=1, max_length=100)

    @field_validator("question")
    @classmethod
    def normalize_question(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("Question cannot be empty")
        return normalized


class RAGSourceResponse(BaseModel):
    citation_index: int
    chunk_id: int
    document_id: int
    document_name: str | None
    chunk_index: int
    score: float
    page_start: int | None
    page_end: int | None


class RAGTimingResponse(BaseModel):
    retrieval_ms: float
    generation_ms: float
    ttft_ms: float | None
    total_ms: float


class RAGUsageResponse(BaseModel):
    input_tokens: int | None
    output_tokens: int | None
    total_tokens: int | None


class RAGQueryResponse(BaseModel):
    answer: str
    sources: list[RAGSourceResponse]
    timing: RAGTimingResponse
    usage: RAGUsageResponse | None



class KnowledgeBaseDocumentOverview(BaseModel):
    document_id: int
    name: str
    status: str
    page_count: int | None
    word_count: int | None
    character_count: int | None
    summary: str | None
    topics: list[str]


class KnowledgeBaseOverviewResponse(BaseModel):
    total_documents: int
    ready_documents: int
    processing_documents: int
    failed_documents: int
    pending_documents: int
    offset: int
    limit: int
    has_more: bool
    documents: list[KnowledgeBaseDocumentOverview]
