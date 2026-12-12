from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from execution_kernel import Principal
import os

import psycopg

from governed_orchestrator import (
    PostgresControlPlaneStore,
    PostgresGovernanceLedger,
)
from memory_service import (
    PostgresMemoryStore,
    MemoryClassification,
    MemoryLifecycleService,
    MemoryNotFound,
    MemoryProvenance,
    MemoryRecord,
    MemoryRetention,
    MemoryScope,
    RetentionClass,
)

NOW = datetime.now(timezone.utc)


def principal(user_id: str = "user-1", org_id: str = "org-1") -> Principal:
    return Principal(user_id=user_id, org_id=org_id)


def record(
    *,
    org_id: str = "org-1",
    scope: MemoryScope = MemoryScope.TENANT,
    owner_user_id: str | None = None,
    retention: MemoryRetention | None = None,
) -> MemoryRecord:
    return MemoryRecord(
        org_id=org_id,
        scope=scope,
        scope_id=owner_user_id if scope is MemoryScope.USER else org_id,
        owner_user_id=owner_user_id,
        content="A bounded memory.",
        classification=MemoryClassification.INTERNAL,
        retention=retention or MemoryRetention(RetentionClass.STANDARD),
        provenance=MemoryProvenance(
            source="task_observation",
            source_id="task-1",
            recorded_by="user-1",
            reason="Capture a verified observation.",
        ),
    )


def expired(
    *,
    org_id: str = "org-1",
    scope: MemoryScope = MemoryScope.TENANT,
    owner_user_id: str | None = None,
) -> MemoryRecord:
    return record(
        org_id=org_id,
        scope=scope,
        owner_user_id=owner_user_id,
        retention=MemoryRetention(
            RetentionClass.EPHEMERAL,
            expires_at=NOW - timedelta(days=1),
        ),
    )


def _dsn() -> str:
    value = os.environ.get("ORQESTRA_TEST_POSTGRES_DSN")
    if not value:
        pytest.skip("Docker PostgreSQL is not running for the live integration test.")
    return value


def _store() -> PostgresMemoryStore:
    dsn = _dsn()
    with psycopg.connect(dsn) as connection:
        connection.execute(
            "TRUNCATE memory_records, governance_events RESTART IDENTITY CASCADE"
        )
    return PostgresMemoryStore(dsn)


def _ledger() -> PostgresGovernanceLedger:
    return PostgresGovernanceLedger(PostgresControlPlaneStore(_dsn()))


def stores() -> list:
    return [pytest.param(_store, id="postgres")]


@pytest.mark.parametrize("build", stores())
def test_delete_removes_the_record_and_fails_closed_elsewhere(build):
    store = build()
    kept = store.write(principal(), record())
    store.delete(principal(), kept.memory_id, scope_id="org-1")

    with pytest.raises(MemoryNotFound):
        store.get(principal(), kept.memory_id, scope_id="org-1")
    with pytest.raises(MemoryNotFound):
        store.delete(principal(), kept.memory_id, scope_id="org-1")

    other = store.write(principal(), record())
    with pytest.raises(MemoryNotFound):
        store.delete(principal("intruder", "org-2"), other.memory_id, scope_id="org-1")
    assert store.get(principal(), other.memory_id, scope_id="org-1") == other

    with pytest.raises(ValueError, match="scope_id"):
        store.delete(principal(), other.memory_id, scope_id="  ")


@pytest.mark.parametrize("build", stores())
def test_delete_removes_expired_records(build):
    store = build()
    stale = store.write(principal(), expired())
    with pytest.raises(MemoryNotFound):
        store.get(principal(), stale.memory_id, scope_id="org-1")

    store.delete(principal(), stale.memory_id, scope_id="org-1")
    with pytest.raises(MemoryNotFound):
        store.delete(principal(), stale.memory_id, scope_id="org-1")


@pytest.mark.parametrize("build", stores())
def test_purge_expired_is_tenant_and_ownership_scoped(build):
    store = build()
    store.write(principal(), expired())
    active = store.write(principal(), record())
    store.write(principal("org2-user", "org-2"), expired(org_id="org-2"))
    store.write(
        principal("writer"),
        expired(scope=MemoryScope.USER, owner_user_id="writer"),
    )

    assert store.purge_expired(principal(), scope_id="org-1") == 1
    assert store.get(principal(), active.memory_id, scope_id="org-1") == active
    assert store.purge_expired(principal("intruder", "org-2"), scope_id="org-1") == 0

    assert store.purge_expired(principal("reader"), scope_id="writer") == 0
    assert store.purge_expired(principal("writer"), scope_id="writer") == 1
    assert store.purge_expired(principal(), scope_id="org-1") == 0
    assert store.purge_expired(principal("org2-user", "org-2"), scope_id="org-2") == 1

    with pytest.raises(ValueError, match="scope_id"):
        store.purge_expired(principal(), scope_id=" ")


def test_lifecycle_service_records_identifier_only_audit_events():
    store = _store()
    ledger = _ledger()
    service = MemoryLifecycleService(store, audit_sink=ledger)
    victim = store.write(principal(), record())
    store.write(principal(), expired())

    service.delete(principal(), victim.memory_id, scope_id="org-1")
    purged = service.purge_expired(principal(), scope_id="org-1")

    assert purged == 1
    events = ledger.events_for(principal())
    assert [event.event_type for event in events] == [
        "memory.record.deleted",
        "memory.retention.purged",
    ]
    deleted, retention = events
    assert deleted.org_id == "org-1"
    assert deleted.actor_user_id == "user-1"
    assert deleted.decision == "allow"
    assert deleted.payload == {"memory_id": victim.memory_id, "scope_id": "org-1"}
    assert retention.payload == {"scope_id": "org-1", "records": 1}
    assert "content" not in deleted.payload
    assert "content" not in retention.payload


def test_lifecycle_service_skips_audit_when_nothing_was_purged():
    ledger = _ledger()
    service = MemoryLifecycleService(_store(), audit_sink=ledger)

    assert service.purge_expired(principal(), scope_id="org-1") == 0
    assert ledger.events_for(principal()) == ()


def test_lifecycle_service_propagates_store_failure_without_audit_event():
    ledger = _ledger()
    service = MemoryLifecycleService(_store(), audit_sink=ledger)

    with pytest.raises(MemoryNotFound):
        service.delete(principal(), "missing-record", scope_id="org-1")
    assert ledger.events_for(principal()) == ()


def test_lifecycle_service_requires_store_and_audit_sink():
    with pytest.raises(ValueError, match="store"):
        MemoryLifecycleService(None, audit_sink=_ledger())
    with pytest.raises(ValueError, match="audit_sink"):
        MemoryLifecycleService(_store(), audit_sink=None)
