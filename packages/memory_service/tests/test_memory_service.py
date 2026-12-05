from datetime import datetime, timedelta, timezone

import pytest

from execution_kernel import Principal
from memory_service import (
    InMemoryMemoryStore,
    MemoryAuthorizationError,
    MemoryClassification,
    MemoryNotFound,
    MemoryProvenance,
    MemoryRecord,
    MemoryRetention,
    MemoryScope,
    RetentionClass,
)
from memory_service.sqlite_store import SQLiteMemoryStore


def principal(user_id: str, org_id: str = "org-1") -> Principal:
    return Principal(user_id=user_id, org_id=org_id)


def record(
    *,
    org_id: str = "org-1",
    scope: MemoryScope = MemoryScope.TENANT,
    owner_user_id: str | None = None,
    classification: MemoryClassification = MemoryClassification.INTERNAL,
    retention: MemoryRetention | None = None,
) -> MemoryRecord:
    return MemoryRecord(
        org_id=org_id,
        scope=scope,
        scope_id=owner_user_id if scope is MemoryScope.USER else org_id,
        owner_user_id=owner_user_id,
        content="A bounded memory.",
        classification=classification,
        retention=retention
        or MemoryRetention(RetentionClass.STANDARD),
        provenance=MemoryProvenance(
            source="task_observation",
            source_id="task-1",
            recorded_by="user-1",
            reason="Capture a verified observation.",
        ),
    )


def test_memory_writes_and_reads_are_tenant_and_scope_isolated():
    store = InMemoryMemoryStore()
    tenant_memory = store.write(principal("writer"), record())
    private_memory = store.write(
        principal("writer"),
        record(scope=MemoryScope.USER, owner_user_id="writer"),
    )

    assert store.get(principal("reader"), tenant_memory.memory_id, scope_id="org-1") == tenant_memory
    assert store.retrieve(principal("reader"), scope_id="org-1") == (tenant_memory,)
    with pytest.raises(MemoryAuthorizationError):
        store.get(principal("other", "org-2"), tenant_memory.memory_id, scope_id="org-1")
    with pytest.raises(MemoryAuthorizationError):
        store.get(principal("reader"), private_memory.memory_id, scope_id="writer")


def test_classification_and_retention_metadata_are_validated():
    with pytest.raises(ValueError, match="classification"):
        MemoryRecord(
            org_id="org-1",
            scope=MemoryScope.TENANT,
            scope_id="org-1",
            content="content",
            classification="secret",  # type: ignore[arg-type]
            retention=MemoryRetention(RetentionClass.STANDARD),
            provenance=record().provenance,
        )
    with pytest.raises(ValueError, match="requires expires_at"):
        MemoryRetention(RetentionClass.EPHEMERAL)
    with pytest.raises(ValueError, match="timezone"):
        MemoryRetention(RetentionClass.TASK, datetime.now())
    with pytest.raises(ValueError, match="scope_id"):
        MemoryRecord(
            org_id="org-1",
            scope=MemoryScope.TENANT,
            scope_id="another-scope",
            content="content",
            classification=MemoryClassification.INTERNAL,
            retention=MemoryRetention(RetentionClass.STANDARD),
            provenance=record().provenance,
        )
    with pytest.raises(ValueError, match="scope_id"):
        MemoryRecord(
            org_id="org-1",
            scope=MemoryScope.USER,
            scope_id="another-user",
            owner_user_id="user-1",
            content="content",
            classification=MemoryClassification.INTERNAL,
            retention=MemoryRetention(RetentionClass.STANDARD),
            provenance=record().provenance,
        )


def test_provenance_is_required():
    with pytest.raises(TypeError):
        MemoryRecord(  # type: ignore[call-arg]
            org_id="org-1",
            scope=MemoryScope.TENANT,
            scope_id="scope-1",
            content="content",
            classification=MemoryClassification.INTERNAL,
            retention=MemoryRetention(RetentionClass.STANDARD),
        )
    with pytest.raises(ValueError, match="source"):
        MemoryProvenance("", "source-1", "user-1", "reason")


def test_retrieval_is_bounded_and_excludes_expired_records():
    store = InMemoryMemoryStore(max_results=2)
    for _ in range(3):
        store.write(principal("writer"), record())
    expired = record(
        retention=MemoryRetention(
            RetentionClass.TASK,
            datetime.now(timezone.utc) - timedelta(seconds=1),
        )
    )
    store.write(principal("writer"), expired)

    assert len(store.retrieve(principal("reader"), scope_id="org-1", limit=2)) == 2
    assert expired.memory_id not in {
        item.memory_id for item in store.retrieve(principal("reader"), scope_id="org-1", limit=2)
    }
    with pytest.raises(ValueError, match="between"):
        store.retrieve(principal("reader"), scope_id="org-1", limit=3)


def test_sqlite_memory_store_preserves_tenant_scope_after_reopen(tmp_path):
    database = tmp_path / "memory.sqlite"
    first_store = SQLiteMemoryStore(str(database))
    tenant_memory = first_store.write(principal("writer"), record())
    first_store.close()

    second_store = SQLiteMemoryStore(str(database))
    assert second_store.get(principal("reader"), tenant_memory.memory_id, scope_id="org-1") == tenant_memory
    with pytest.raises(MemoryAuthorizationError):
        second_store.get(principal("other", "org-2"), tenant_memory.memory_id, scope_id="org-1")
    second_store.close()
