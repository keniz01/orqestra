from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from execution_kernel import Principal
from memory_service import (
    MemoryClassification,
    MemoryProvenance,
    MemoryRecord,
    MemoryRetention,
    MemoryScope,
    RetentionClass,
)
from read_workflows import (
    ContextAssembler,
    ContextPolicy,
    ContextScopeError,
    estimate_tokens,
)
from semantic_catalog import (
    CatalogPolicy,
    Classification,
    DataSourceMetadata,
    Provenance,
    SourceKind,
)


NOW = datetime(2026, 11, 25, 12, tzinfo=timezone.utc)


# Explicit test fixtures (Wave 3-C): minimal CatalogReader/MemoryReader
# doubles for assembler-logic tests. Store authority semantics are covered
# by live PostgreSQL tests (semantic_catalog/memory_service suites).
class _FakeCatalog:
    def __init__(self, sources=()) -> None:
        self._sources = tuple(sources)

    def read(self, principal, policy=None):
        return tuple(s for s in self._sources if s.tenant_id == principal.org_id)


class _FakeMemoryStore:
    def __init__(self) -> None:
        self._records: list = []

    def write(self, principal, record):
        self._records.append(record)
        return record

    def retrieve(self, principal, *, scope_id, classification=None, limit=10):
        now = datetime.now(timezone.utc)
        records = [
            r for r in self._records
            if r.org_id == principal.org_id
            and r.scope_id == scope_id
            and r.retention.is_active(now)
            and (classification is None or r.classification is classification)
        ]
        records.sort(key=lambda r: r.created_at, reverse=True)
        return tuple(records[:limit])


def principal(org_id: str = "org-1") -> Principal:
    return Principal(user_id="user-1", org_id=org_id)


def source(org_id: str, source_id: str, classification: Classification) -> DataSourceMetadata:
    return DataSourceMetadata(
        tenant_id=org_id,
        source_id=source_id,
        name=source_id,
        kind=SourceKind.WAREHOUSE,
        classification=classification,
        provenance=Provenance("scanner", source_id, NOW, "catalog-job"),
    )


def memory(
    *,
    org_id: str = "org-1",
    classification: MemoryClassification = MemoryClassification.INTERNAL,
    retention: MemoryRetention | None = None,
) -> MemoryRecord:
    return MemoryRecord(
        org_id=org_id,
        scope=MemoryScope.TENANT,
        scope_id=org_id,
        content="verified context",
        classification=classification,
        retention=retention or MemoryRetention(RetentionClass.STANDARD),
        provenance=MemoryProvenance("test", "record-1", "user-1", "verified"),
    )


def test_assembler_keeps_catalog_and_memory_tenant_isolated():
    catalog = _FakeCatalog(
        (source("org-1", "orders", Classification.PUBLIC), source("org-2", "secret", Classification.PUBLIC))
    )
    store = _FakeMemoryStore()
    visible = store.write(principal(), memory())
    store.write(principal("org-2"), memory(org_id="org-2"))

    context = ContextAssembler(catalog, store).assemble(principal())

    assert context.tenant_id == "org-1"
    assert [item.source_id for item in context.catalog] == ["orders"]
    assert context.memories == (visible,)


def test_assembler_rejects_cross_tenant_context_from_a_reader():
    class LeakingCatalog:
        def read(self, principal: Principal, policy: CatalogPolicy):
            return (source("org-2", "wrong-tenant", Classification.PUBLIC),)

    with pytest.raises(ContextScopeError):
        ContextAssembler(LeakingCatalog(), _FakeMemoryStore()).assemble(principal())


def test_assembler_filters_classification_and_preserves_provenance():
    catalog_source = source("org-1", "orders", Classification.PUBLIC)
    store = _FakeMemoryStore()
    allowed = store.write(principal(), memory(classification=MemoryClassification.PUBLIC))
    store.write(principal(), memory(classification=MemoryClassification.CONFIDENTIAL))

    context = ContextAssembler(
        _FakeCatalog((catalog_source,)),
        store,
    ).assemble(
        principal(),
        ContextPolicy(
            catalog=CatalogPolicy(max_classification=Classification.PUBLIC),
            max_memory_classification=MemoryClassification.PUBLIC,
        ),
    )

    assert context.catalog[0].provenance == catalog_source.provenance
    assert context.memories == (allowed,)
    assert context.memories[0].provenance.source == "test"


def test_assembler_excludes_expired_memory_and_bounds_context():
    store = _FakeMemoryStore()
    current = store.write(principal(), memory())
    expired = store.write(
        principal(),
        memory(
            retention=MemoryRetention(
                RetentionClass.TASK,
                datetime.now(timezone.utc) - timedelta(seconds=1),
            )
        ),
    )
    catalog = _FakeCatalog(
        tuple(source("org-1", f"source-{index}", Classification.PUBLIC) for index in range(3))
    )

    context = ContextAssembler(catalog, store).assemble(
        principal(),
        ContextPolicy(catalog_limit=1, memory_limit=1, total_limit=2),
    )

    assert context.size == 2
    assert len(context.catalog) == 1
    assert context.memories == (current,)
    assert expired.memory_id not in {item.memory_id for item in context.memories}


def test_fake_catalog_reads_only_the_principal_tenant():
    catalog = _FakeCatalog(
        (
            source("org-1", "orders", Classification.PUBLIC),
            source("org-2", "secret", Classification.PUBLIC),
        )
    )

    context = ContextAssembler(catalog, _FakeMemoryStore()).assemble(principal())

    assert [item.source_id for item in context.catalog] == ["orders"]


def test_estimate_tokens_is_conservative_and_rejects_non_strings():
    assert estimate_tokens("") == 0
    assert estimate_tokens("abcd") == 1
    assert estimate_tokens("abcde") == 2
    with pytest.raises(ValueError):
        estimate_tokens(3)  # type: ignore[arg-type]


def test_context_policy_rejects_nonpositive_token_budget():
    with pytest.raises(ValueError, match="max_context_tokens"):
        ContextPolicy(max_context_tokens=0)


def test_assembler_trims_context_to_the_token_budget():
    catalog = _FakeCatalog(
        (
            source("org-1", "a" * 400, Classification.PUBLIC),
            source("org-1", "b" * 400, Classification.PUBLIC),
        )
    )

    context = ContextAssembler(catalog, _FakeMemoryStore()).assemble(
        principal(), ContextPolicy(max_context_tokens=500)
    )

    assert [item.source_id for item in context.catalog] == ["a" * 400]
    assert context.token_estimate <= 500


def test_assembler_default_budget_keeps_small_context():
    catalog = _FakeCatalog((source("org-1", "orders", Classification.PUBLIC),))
    store = _FakeMemoryStore()
    stored = store.write(principal(), memory())

    context = ContextAssembler(catalog, store).assemble(principal())

    assert [item.source_id for item in context.catalog] == ["orders"]
    assert context.memories == (stored,)
