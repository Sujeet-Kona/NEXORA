class NexoraError(Exception):
    """Base exception for expected application errors."""


class InvalidUserIdError(NexoraError):
    """Raised when a user ID is not a positive integer."""


class UserNotFoundError(NexoraError):
    """Raised when a requested user does not exist."""


class UserAlreadyExistsError(NexoraError):
    """Raised when attempting to create a user with an existing email."""


class InvalidCredentialsError(NexoraError):
    """Raised when authentication credentials are invalid."""


class TooManyLoginAttemptsError(NexoraError):
    """Raised when login attempts for an account are temporarily throttled."""

    def __init__(
        self,
        message: str = "Too many login attempts",
        *,
        retry_after: int = 0,
    ):
        super().__init__(message)
        self.retry_after = retry_after


class OrganizationNotFoundError(NexoraError):
    """Raised when an organization does not exist."""


class OrganizationMembershipRequiredError(NexoraError):
    """Raised when a user is not a member of an organization."""


class OrganizationAccessDeniedError(NexoraError):
    """Raised when a user lacks sufficient organization privileges."""


class OrganizationMembershipAlreadyExistsError(NexoraError):
    """Raised when a user is already a member of an organization."""


class DocumentNotFoundError(NexoraError):
    """Raised when a requested document does not exist."""


class InvalidDocumentUploadError(NexoraError):
    """Raised when an uploaded document is invalid."""


class DocumentUploadFailedError(NexoraError):
    """Raised when document storage/finalization fails."""


class DocumentExtractionError(NexoraError):
    """Raised when document text extraction fails."""


class EmptyDocumentTextError(DocumentExtractionError):
    """Raised when a document yields no extractable text."""


class DocumentDeletionFailedError(NexoraError):
    """Raised when document vectors cannot be purged during deletion."""


class InvalidDocumentStatusTransitionError(NexoraError):
    """Raised when a document status change is not a valid transition."""


class LLMGenerationError(NexoraError):
    """Raised when the LLM provider cannot produce an answer."""


class LLMConfigurationError(NexoraError):
    """Raised when the LLM provider is misconfigured."""


class VectorStoreError(NexoraError):
    """Raised when the vector store backend (Qdrant) fails a
    read/write/delete operation on the underlying network/server."""


class RerankingError(NexoraError):
    """Raised when the retrieval cross-encoder cannot safely rerank candidates."""
