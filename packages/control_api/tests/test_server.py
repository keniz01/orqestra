from datetime import datetime, timezone

from control_api.audit import persist_kernel_audit
from execution_kernel import AuditEvent


class _RecordingStore:
    def __init__(self) -> None:
        self.events = []

    def append(self, event) -> None:
        self.events.append(event)


def test_kernel_audit_is_persisted_as_tenant_scoped_governance_event():
    store = _RecordingStore()
    occurred_at = datetime(2026, 1, 2, tzinfo=timezone.utc)
    event = AuditEvent(
        event_type="capability_decision",
        user_id="user-1",
        org_id="org-1",
        capability="data.execute_read_query",
        database_id="analytics",
        decision="deny",
        reason="Policy denied.",
        query_hash="query-hash",
        task_id="task-1",
        agent_id="agent-1",
        occurred_at=occurred_at,
        payload={"policy_version": "v1"},
    )

    persist_kernel_audit(store, event)

    assert len(store.events) == 1
    persisted = store.events[0]
    assert persisted.org_id == "org-1"
    assert persisted.actor_user_id == "user-1"
    assert persisted.event_type == "kernel.capability_decision"
    assert persisted.decision == "deny"
    assert persisted.task_id == "task-1"
    assert persisted.capability == "data.execute_read_query"
    assert persisted.payload == {
        "policy_version": "v1",
        "database_id": "analytics",
        "query_hash": "query-hash",
        "agent_id": "agent-1",
        "occurred_at": occurred_at.isoformat(),
    }
