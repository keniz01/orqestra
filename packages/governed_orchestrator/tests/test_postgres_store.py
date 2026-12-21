from __future__ import annotations

import os
from uuid import uuid4

import pytest

from execution_kernel import AgentIdentity, Principal
from governance import GovernanceEvent, LedgerConflict
from governed_orchestrator import (
    PostgresAgentRegistry,
    PostgresControlPlaneStore,
    PostgresIdempotencyStore,
    PostgresTaskRepository,
    PostgresWorkflowReportStore,
)
from read_workflows import ReadWorkflowReport, WorkflowResultState
from task_runtime import PlanStep, TaskScopeError, TaskStatus
from temporal_workflows import IdempotencyConflict


pytestmark = pytest.mark.live


def _dsn() -> str:
    value = os.environ.get("ORQESTRA_TEST_POSTGRES_DSN")
    if not value:
        pytest.skip("Docker PostgreSQL is not running for the live integration test.")
    return value


def test_postgres_control_plane_survives_reopen_and_preserves_tenant_scope():
    dsn = _dsn()
    principal = Principal("user-1", "org-1", frozenset({"viewer"}))
    other_principal = Principal("user-2", "org-2", frozenset({"viewer"}))
    store = PostgresControlPlaneStore(dsn)
    tasks = PostgresTaskRepository(store)
    task = tasks.create(principal, "read revenue", [PlanStep("read", "catalog.metric")])
    task = tasks.transition(
        principal,
        task.task_id,
        TaskStatus.RUNNING,
        expected_version=task.version,
    )
    step_results = PostgresIdempotencyStore(store)
    recorded = step_results.execute(
        principal.org_id,
        f"{task.task_id}:read",
        "hash-1",
        lambda: {"state": "succeeded", "value": {"rows": 1}},
    )
    assert recorded == {"state": "succeeded", "value": {"rows": 1}}
    with pytest.raises(IdempotencyConflict):
        step_results.execute(
            principal.org_id,
            f"{task.task_id}:read",
            "hash-2",
            lambda: {"state": "failed"},
        )
    PostgresWorkflowReportStore(store).save(
        principal.org_id,
        ReadWorkflowReport(
            "read revenue",
            WorkflowResultState.PARTIAL,
            {},
            (),
            (),
            None,
            task.task_id,
        ),
    )

    reopened = PostgresControlPlaneStore(dsn)
    assert PostgresTaskRepository(reopened).get(principal, task.task_id).status is TaskStatus.RUNNING
    reopened_record = PostgresIdempotencyStore(reopened).get(
        principal.org_id, f"{task.task_id}:read"
    )
    assert reopened_record is not None
    assert reopened_record.response == {"state": "succeeded", "value": {"rows": 1}}
    assert (
        PostgresWorkflowReportStore(reopened)
        .get(principal.org_id, task.task_id)
        .trace_id
        == task.task_id
    )
    with pytest.raises(TaskScopeError):
        PostgresTaskRepository(reopened).get(other_principal, task.task_id)


def test_postgres_governance_events_form_a_hash_chain():
    dsn = _dsn()
    store = PostgresControlPlaneStore(dsn)
    first = GovernanceEvent(
        org_id="org-a",
        event_type="security.first",
        actor_user_id="user-a",
        decision="deny",
        reason="First event.",
    )
    second = GovernanceEvent(
        org_id="org-a",
        event_type="security.second",
        actor_user_id="user-a",
        decision="allow",
        reason="Second event.",
    )

    store.append(first)
    store.append(second)

    import psycopg
    from psycopg.rows import dict_row

    with psycopg.connect(dsn, row_factory=dict_row) as connection:
        rows = connection.execute(
            """
            SELECT prev_audit_hash, audit_hash
            FROM governance_events
            WHERE event_id IN (%s, %s)
            ORDER BY sequence
            """,
            (first.event_id, second.event_id),
        ).fetchall()

    assert rows[0]["prev_audit_hash"] == ""
    assert rows[0]["audit_hash"]
    assert rows[1]["prev_audit_hash"] == rows[0]["audit_hash"]
    assert rows[1]["audit_hash"]
    store.verify_audit_chain(Principal("audit-user", "org-a", frozenset()))


def test_postgres_governance_audit_chain_detects_tampering():
    dsn = _dsn()
    store = PostgresControlPlaneStore(dsn)
    principal = Principal("audit-user", "org-tamper", frozenset())
    store.append(
        GovernanceEvent(
            org_id=principal.org_id,
            event_type="security.tamper",
            actor_user_id=principal.user_id,
            decision="deny",
            reason="Original event.",
        )
    )

    import psycopg

    with psycopg.connect(dsn) as connection:
        connection.execute(
            "ALTER TABLE governance_events DISABLE TRIGGER governance_events_append_only"
        )
        connection.execute(
            """
            UPDATE governance_events
            SET reason = 'Tampered event.'
            WHERE org_id = %s
            """,
            (principal.org_id,),
        )
        connection.execute(
            "ALTER TABLE governance_events ENABLE TRIGGER governance_events_append_only"
        )
        connection.commit()

    with pytest.raises(LedgerConflict, match="hash chain"):
        store.verify_audit_chain(principal)


def test_postgres_events_for_limit_returns_the_newest_events_in_order():
    dsn = _dsn()
    org_id = f"org-limit-{__import__('uuid').uuid4()}"
    principal = Principal("user-1", org_id, frozenset({"viewer"}))
    store = PostgresControlPlaneStore(dsn)
    first = GovernanceEvent(
        org_id=org_id,
        event_type="test.first",
        actor_user_id="user-1",
        decision="allow",
        reason="first",
    )
    second = GovernanceEvent(
        org_id=org_id,
        event_type="test.second",
        actor_user_id="user-1",
        decision="allow",
        reason="second",
    )
    store.append(first)
    store.append(second)

    assert [event.event_type for event in store.events_for(principal)] == [
        "test.first",
        "test.second",
    ]
    assert [
        event.event_type for event in store.events_for(principal, limit=1)
    ] == ["test.second"]
    with pytest.raises(ValueError):
        store.events_for(principal, limit=0)


def test_postgres_agent_registry_is_tenant_scoped_and_revocable():
    dsn = _dsn()
    principal = Principal("owner-1", "org-1", frozenset({"admin"}))
    other = Principal("owner-2", "org-2", frozenset({"admin"}))
    registry = PostgresAgentRegistry(PostgresControlPlaneStore(dsn))
    agent = AgentIdentity(
        agent_id=f"agent-{uuid4()}",
        org_id="org-1",
        owner_user_id="owner-1",
        allowed_capabilities=frozenset({"data.execute_read_query"}),
    )

    registry.register(principal, agent)

    assert registry.get("org-1", agent.agent_id) == agent
    assert registry.get("org-2", agent.agent_id) is None
    with pytest.raises(PermissionError):
        registry.register(other, agent)

    revoked = registry.revoke(principal, agent.agent_id)

    assert revoked.active is False
    assert registry.get("org-1", agent.agent_id).active is False
    with pytest.raises(LookupError):
        registry.revoke(principal, f"missing-{uuid4()}")
