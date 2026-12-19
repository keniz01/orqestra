from __future__ import annotations

import os

import psycopg

import pytest
from execution_kernel import Principal
from semantic_catalog import (
    CatalogPolicy,
    Classification,
    HashEmbeddingProvider,
)
from semantic_catalog import PostgresCatalogEmbeddingIndex


def principal(org_id: str) -> Principal:
    return Principal(user_id="user-1", org_id=org_id)


def test_retrieval_is_durable_tenant_scoped_and_policy_filtered():
    dsn = os.environ.get("ORQESTRA_TEST_POSTGRES_DSN")
    if not dsn:
        pytest.skip("Docker PostgreSQL is not running for the live integration test.")
    with psycopg.connect(dsn) as connection:
        connection.execute("TRUNCATE catalog_embeddings RESTART IDENTITY CASCADE")
    index = PostgresCatalogEmbeddingIndex(dsn, HashEmbeddingProvider(1536))
    index.index(principal("org-1"), "orders", "customer orders revenue", Classification.PUBLIC)
    index.index(principal("org-1"), "secret", "restricted customer revenue", Classification.RESTRICTED)
    index.index(principal("org-2"), "other", "customer orders", Classification.PUBLIC)

    result = index.search(
        principal("org-1"),
        "customer revenue",
        policy=CatalogPolicy(max_classification=Classification.PUBLIC),
    )

    assert result[0][0] == "orders"
    assert "secret" not in {item[0] for item in result}
    assert index.search(principal("org-2"), "customer")[0][0] == "other"
