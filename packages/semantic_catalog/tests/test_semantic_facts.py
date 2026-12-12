from __future__ import annotations

import os

import psycopg

import pytest
from execution_kernel import Principal
from semantic_catalog import (
    BusinessMetric,
    CatalogPolicy,
    CatalogScopeError,
    Classification,
    LineageEdge,
    SemanticEntity,
    SemanticRelationship,
)
from semantic_catalog import PostgresSemanticFacts


def _dsn() -> str:
    value = os.environ.get("ORQESTRA_TEST_POSTGRES_DSN")
    if not value:
        pytest.skip("Docker PostgreSQL is not running for the live integration test.")
    return value


def _facts() -> PostgresSemanticFacts:
    dsn = _dsn()
    with psycopg.connect(dsn) as connection:
        connection.execute("TRUNCATE semantic_facts RESTART IDENTITY CASCADE")
    return PostgresSemanticFacts(dsn)


def principal(org_id: str) -> Principal:
    return Principal(user_id="user-1", org_id=org_id)


def test_semantic_facts_are_durable_and_policy_filtered():
    facts = _facts()
    facts.put_entity(
        principal("org-1"),
        SemanticEntity("org-1", "customer", "Customer", classification=Classification.PUBLIC),
    )
    facts.put_entity(
        principal("org-2"),
        SemanticEntity("org-2", "customer", "Other", classification=Classification.PUBLIC),
    )
    facts.put_relationship(
        principal("org-1"),
        SemanticRelationship("org-1", "customer-orders", "customer", "order", "owns")
    )
    facts.put_metric(
        principal("org-1"),
        BusinessMetric("org-1", "revenue", "Revenue", "sum(order.total)"),
    )
    facts.put_lineage(
        principal("org-1"),
        LineageEdge("org-1", "orders-to-revenue", "orders.total", "revenue"),
    )

    assert [item.name for item in facts.read_entities(principal("org-1"))] == ["Customer"]
    assert facts.read_entities(principal("org-2"))[0].tenant_id == "org-2"
    assert facts.read_relationships(principal("org-1"))[0].relationship_type == "owns"
    assert facts.read_metrics(principal("org-1"))[0].metric_id == "revenue"
    assert facts.read_lineage(principal("org-1"))[0].downstream == "revenue"

    facts.put_entity(
        principal("org-1"),
        SemanticEntity("org-1", "secret", "Secret", classification=Classification.RESTRICTED)
    )
    assert facts.read_entities(
        principal("org-1"),
        CatalogPolicy(max_classification=Classification.PUBLIC),
    )[0].entity_id == "customer"


def test_semantic_fact_write_rejects_payload_tenant_mismatch():
    facts = _facts()

    with pytest.raises(CatalogScopeError, match="another tenant"):
        facts.put_entity(
            principal("org-1"),
            SemanticEntity("org-2", "customer", "Other"),
        )
