"""Semantic catalog errors and policy (PostgreSQL impl in postgres_repository)."""

from __future__ import annotations

from dataclasses import dataclass


from .models import (
    Classification,
    ColumnMetadata,
    DataSourceMetadata,
    TableMetadata,
)


class CatalogScopeError(PermissionError):
    """Raised when a catalog record is outside the caller's tenant."""


class CatalogConflict(ValueError):
    """Raised when a tenant already has a source with the same identifier."""


@dataclass(frozen=True, slots=True)
class CatalogPolicy:
    """Allowlist policy for metadata reads."""

    max_classification: Classification = Classification.INTERNAL
    allowed_source_ids: frozenset[str] | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.max_classification, Classification):
            raise ValueError("max_classification must be a Classification")
        if self.allowed_source_ids is not None:
            object.__setattr__(
                self, "allowed_source_ids", frozenset(self.allowed_source_ids)
            )

    def allows_source(self, source: DataSourceMetadata) -> bool:
        return (
            source.classification <= self.max_classification
            and (
                self.allowed_source_ids is None
                or source.source_id in self.allowed_source_ids
            )
        )

    def allows_table(self, table: TableMetadata) -> bool:
        return table.classification <= self.max_classification

    def allows_column(self, column: ColumnMetadata) -> bool:
        return column.classification <= self.max_classification


