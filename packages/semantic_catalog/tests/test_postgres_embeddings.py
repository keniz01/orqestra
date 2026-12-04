from __future__ import annotations

from unittest.mock import patch

import pytest
from execution_kernel import Principal
from semantic_catalog import CatalogScopeError, Classification, DataSourceMetadata, SourceKind
from semantic_catalog.postgres_repository import PostgresSemanticCatalog


class _Connection:
    def __init__(self) -> None:
        self.calls: list[tuple[str, object]] = []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return False

    def execute(self, query, params=()):
        self.calls.append((query, params))


class _Provider:
    model = "text-embedding-3-small"
    dimensions = 1536

    def embed(self, text: str):
        assert text
        return [0.25] * self.dimensions


def _source() -> DataSourceMetadata:
    return DataSourceMetadata(
        tenant_id="org-1",
        source_id="warehouse",
        name="warehouse",
        kind=SourceKind.WAREHOUSE,
        classification=Classification.PUBLIC,
    )


def test_postgres_catalog_stores_ready_embedding_without_queueing_job():
    connection = _Connection()
    with patch(
        "semantic_catalog.postgres_repository.psycopg.connect",
        return_value=connection,
    ):
        PostgresSemanticCatalog(
            "postgresql://test",
            embedding_provider=_Provider(),
        ).upsert(Principal("user-1", "org-1"), _source())

    embedding_insert = connection.calls[2]
    assert "catalog_embeddings" in embedding_insert[0]
    assert embedding_insert[1][6] == "ready"
    assert embedding_insert[1][7].startswith("[0.25")
    assert not any("embedding_jobs" in query for query, _ in connection.calls)


def test_postgres_catalog_rejects_non_contract_embedding_dimensions():
    class WrongDimensions(_Provider):
        dimensions = 768

    with pytest.raises(ValueError, match="1536-dimensional"):
        PostgresSemanticCatalog(
            "postgresql://test",
            embedding_provider=WrongDimensions(),
        ).upsert(Principal("user-1", "org-1"), _source())


def test_postgres_catalog_rejects_cross_tenant_write_before_connecting():
    with patch("semantic_catalog.postgres_repository.psycopg.connect") as connect:
        with pytest.raises(CatalogScopeError, match="another tenant"):
            PostgresSemanticCatalog("postgresql://test").upsert(
                Principal("user-1", "org-2"),
                _source(),
            )
    connect.assert_not_called()
