"""Tenant-scoped memory contracts and bounded reference store."""

from .models import (
    MemoryAuthorizer,
    MemoryClassification,
    MemoryProvenance,
    MemoryRecord,
    MemoryRetention,
    MemoryScope,
    RetentionClass,
)
from .store import InMemoryMemoryStore, MemoryAuthorizationError, MemoryNotFound
from .postgres_store import EmbeddingProvider, PostgresMemoryStore
from .openai_embedding import (
    OllamaEmbeddingProvider,
    OpenAICompatibleEmbeddingProvider,
    OpenAIEmbeddingProvider,
)
from .embedding_worker import EmbeddingJobWorker
from .redaction import (
    PresidioRedactionProvider,
    RedactionProvider,
    RedactionProviderError,
    RedactionUnavailableError,
    TenantScopedRedactionBoundary,
)
from .lifecycle import MemoryLifecycleService, MemoryLifecycleStore

__all__ = [
    "InMemoryMemoryStore",
    "MemoryAuthorizationError",
    "MemoryAuthorizer",
    "MemoryClassification",
    "MemoryLifecycleService",
    "MemoryLifecycleStore",
    "MemoryNotFound",
    "MemoryProvenance",
    "MemoryRecord",
    "MemoryRetention",
    "MemoryScope",
    "RetentionClass",
    "EmbeddingProvider",
    "PostgresMemoryStore",
    "OpenAIEmbeddingProvider",
    "OpenAICompatibleEmbeddingProvider",
    "OllamaEmbeddingProvider",
    "EmbeddingJobWorker",
    "PresidioRedactionProvider",
    "RedactionProvider",
    "RedactionProviderError",
    "RedactionUnavailableError",
    "TenantScopedRedactionBoundary",
]
