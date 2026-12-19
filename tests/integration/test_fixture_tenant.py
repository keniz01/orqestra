from __future__ import annotations

import pytest

from memory_service import MemoryClassification
from read_workflows import ContextAssembler
from scripts.seed_fixture_tenant import seed_fixture_tenant


pytestmark = pytest.mark.live


def test_seeded_fixture_tenant_yields_policy_filtered_context(governance_harness):
    harness = governance_harness
    principal = harness.actor

    counts = seed_fixture_tenant(harness.catalog, harness.memory, principal)

    assert counts == {"sources": 2, "memories": 4}
    sources = harness.catalog.read(principal)
    assert len(sources) == 2
    assert all(source.tables for source in sources)

    context = ContextAssembler(harness.catalog, harness.memory).assemble(principal)

    assert len(context.catalog) == 2
    customers = next(
        table
        for source in context.catalog
        for table in source.tables
        if table.name == "customers"
    )
    assert "email" not in {column.name for column in customers.columns}
    assert {memory.classification for memory in context.memories} == {
        MemoryClassification.PUBLIC,
        MemoryClassification.INTERNAL,
    }
    assert len(harness.memory.retrieve(principal, scope_id=principal.org_id)) == 4
    assert context.size >= 4


def test_seeded_fixture_tenant_is_idempotent_and_tenant_isolated(governance_harness):
    harness = governance_harness
    principal = harness.actor

    seed_fixture_tenant(harness.catalog, harness.memory, principal)
    seed_fixture_tenant(harness.catalog, harness.memory, principal)

    assert len(harness.catalog.read(principal)) == 2
    assert len(harness.memory.retrieve(principal, scope_id=principal.org_id)) == 4
    assert harness.catalog.read(harness.other_tenant) == ()
    assert (
        harness.memory.retrieve(
            harness.other_tenant, scope_id=harness.other_tenant.org_id
        )
        == ()
    )
