"""Tenant-scoped semantic catalog contracts and reference implementation."""

from .catalog import CatalogConflict, CatalogPolicy, CatalogScopeError, InMemorySemanticCatalog
from .models import (
    Classification,
    Column,
    ColumnMetadata,
    DataSource,
    DataSourceMetadata,
    Freshness,
    Provenance,
    SourceKind,
    Table,
    TableMetadata,
)
from .repository import CatalogRepository, MetadataCollector, MetadataIngestionService
from .postgres_repository import (
    PostgresCatalogEmbeddingIndex,
    PostgresSemanticCatalog,
    PostgresSemanticFacts,
)
from .semantic_models import (
    BusinessMetric,
    LineageEdge,
    SemanticEntity,
    SemanticRelationship,
)
from .semantic_repository import SemanticFactRepository
from .quality import QualityMetadata, QualityStatus
from .retrieval import EmbeddingProvider, HashEmbeddingProvider

__all__ = [
    "CatalogConflict",
    "CatalogPolicy",
    "CatalogScopeError",
    "CatalogRepository",
    "BusinessMetric",
    "Classification",
    "Column",
    "ColumnMetadata",
    "DataSource",
    "DataSourceMetadata",
    "Freshness",
    "InMemorySemanticCatalog",
    "MetadataCollector",
    "MetadataIngestionService",
    "Provenance",
    "SourceKind",
    "SemanticEntity",
    "SemanticFactRepository",
    "SemanticRelationship",
    "PostgresSemanticCatalog",
    "PostgresSemanticFacts",
    "PostgresCatalogEmbeddingIndex",
    "LineageEdge",
    "EmbeddingProvider",
    "HashEmbeddingProvider",
    "QualityMetadata",
    "QualityStatus",
    "Table",
    "TableMetadata",
]
