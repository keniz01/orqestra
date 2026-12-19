from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from approval_plane import (
    ApprovalConflict,
    ApprovalDecision,
    ApprovalRepository,
    ApprovalScopeError,
    ApprovalStatus,
    PostgresApprovalRepository,
)
from execution_kernel import Principal


pytestmark = pytest.mark.live


def _dsn() -> str:
    value = os.environ.get("ORQESTRA_TEST_POSTGRES_DSN")
    if not value:
        pytest.skip("Docker PostgreSQL is not running for the live integration test.")
    return value


def principal(user_id: str, org_id: str = "org-1") -> Principal:
    return Principal(user_id=user_id, org_id=org_id, roles=frozenset({"admin"}))


def create_request(store: PostgresApprovalRepository):
    return store.create(
        principal("requester"),
        task_id="task-1",
        capability="data.export_result",
        reason="Export approved customer analysis.",
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
    )


def test_approval_requires_different_principal_and_is_tenant_scoped():
    store = PostgresApprovalRepository(_dsn())
    request = create_request(store)

    with pytest.raises(ApprovalScopeError, match="own request"):
        store.decide(
            principal("requester"),
            request.approval_id,
            ApprovalDecision.APPROVE,
            expected_version=request.version,
        )

    approved = store.decide(
        principal("approver"),
        request.approval_id,
        ApprovalDecision.APPROVE,
        expected_version=request.version,
    )

    assert approved.status is ApprovalStatus.APPROVED
    assert store.is_approved(
        principal("requester"),
        request.approval_id,
        task_id="task-1",
        capability="data.export_result",
    )

    with pytest.raises(ApprovalScopeError):
        store.get(principal("other-user", "other-org"), request.approval_id)


def test_stale_and_expired_approvals_cannot_be_used():
    store = PostgresApprovalRepository(_dsn())
    request = create_request(store)

    with pytest.raises(ApprovalConflict):
        store.decide(
            principal("approver"),
            request.approval_id,
            ApprovalDecision.REJECT,
            expected_version=request.version + 1,
        )

    expired = store.create(
        principal("requester"),
        task_id="task-2",
        capability="data.export_result",
        reason="Expired request.",
        expires_at=datetime.now(timezone.utc) - timedelta(seconds=1),
    )

    assert store.get(principal("approver"), expired.approval_id).status is ApprovalStatus.EXPIRED
    assert not store.is_approved(
        principal("requester"),
        expired.approval_id,
        task_id="task-2",
        capability="data.export_result",
    )


def test_approval_store_emits_governance_events():
    events = []
    store = PostgresApprovalRepository(_dsn(), event_sink=events.append)
    request = create_request(store)

    store.decide(
        principal("approver"),
        request.approval_id,
        ApprovalDecision.REJECT,
        expected_version=request.version,
    )

    assert [event.event_type for event in events] == [
        "approval.created",
        "approval.decided",
    ]
    assert all(event.org_id == "org-1" for event in events)


def test_pending_approvals_are_listed_newest_first_and_tenant_scoped():
    store = PostgresApprovalRepository(_dsn())
    first = create_request(store)
    second = store.create(
        principal("requester"),
        task_id="task-2",
        capability="data.export_result",
        reason="Second pending request.",
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
    )
    decided = create_request(store)
    store.decide(
        principal("approver"),
        decided.approval_id,
        ApprovalDecision.APPROVE,
        expected_version=decided.version,
    )
    expired = store.create(
        principal("requester"),
        task_id="task-3",
        capability="data.export_result",
        reason="Already expired.",
        expires_at=datetime.now(timezone.utc) - timedelta(seconds=1),
    )

    pending = store.list_pending(principal("approver"), limit=100)
    ids = [item.approval_id for item in pending]

    assert second.approval_id in ids
    assert first.approval_id in ids
    assert decided.approval_id not in ids
    assert expired.approval_id not in ids
    assert ids.index(second.approval_id) < ids.index(first.approval_id)
    assert [item.created_at for item in pending] == sorted(
        (item.created_at for item in pending), reverse=True
    )
    assert store.list_pending(principal("approver", "other-org")) == ()

    with pytest.raises(ValueError):
        store.list_pending(principal("approver"), limit=0)


def test_approvals_can_be_listed_for_their_task_and_capability():
    store = PostgresApprovalRepository(_dsn())
    task_id = f"task-{uuid4()}"
    first = store.create(
        principal("requester"),
        task_id=task_id,
        capability="data.export_result",
        reason="First request.",
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
    )
    store.create(
        principal("requester"),
        task_id=task_id,
        capability="data.execute_read_query",
        reason="Other capability.",
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
    )

    listed = store.list_for_task(
        principal("approver"), task_id=task_id, capability="data.export_result"
    )

    assert [item.approval_id for item in listed] == [first.approval_id]
    assert (
        store.list_for_task(
            principal("approver", "other-org"),
            task_id=task_id,
            capability="data.export_result",
        )
        == ()
    )


def test_postgres_approval_adapter_satisfies_repository_contract():
    store = PostgresApprovalRepository(_dsn())

    assert isinstance(store, ApprovalRepository)


def test_postgres_approval_repository_preserves_decisions_after_reopen():
    dsn = _dsn()
    first_store = PostgresApprovalRepository(dsn)
    request = create_request(first_store)
    approved = first_store.decide(
        principal("approver"),
        request.approval_id,
        ApprovalDecision.APPROVE,
        expected_version=request.version,
    )

    second_store = PostgresApprovalRepository(dsn)
    restored = second_store.get(principal("requester"), request.approval_id)
    assert restored.status is ApprovalStatus.APPROVED
    assert restored.version == approved.version
    assert second_store.is_approved(
        principal("requester"),
        request.approval_id,
        task_id="task-1",
        capability="data.export_result",
    )
