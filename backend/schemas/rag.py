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
