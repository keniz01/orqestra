from __future__ import annotations

import os
from datetime import datetime

import psycopg
import pytest

from execution_kernel import Principal
from governance import (
    GovernanceEvent,
    GovernanceRepository,
    LedgerConflict,
)
from governed_orchestrator import PostgresControlPlaneStore, PostgresGovernanceLedger


pytestmark = pytest.mark.live


def _dsn() -> str:
    value = os.environ.get("ORQESTRA_TEST_POSTGRES_DSN")
    if not value:
        pytest.skip("Docker PostgreSQL is not running for the live integration test.")
    return value


def _ledger() -> PostgresGovernanceLedger:
    dsn = _dsn()
    with psycopg.connect(dsn) as connection:
        connection.execute("TRUNCATE governance_events RESTART IDENTITY CASCADE")
    return PostgresGovernanceLedger(PostgresControlPlaneStore(dsn))


def principal(org_id: str = "org-1") -> Principal:
    return Principal(user_id="user-1", org_id=org_id)


def event(event_id: str = "event-1", org_id: str = "org-1") -> GovernanceEvent:
    return GovernanceEvent(
        event_id=event_id,
        org_id=org_id,
        event_type="task.created",
        actor_user_id="user-1",
        decision="allow",
        reason="Task created.",
        task_id="task-1",
    )


def test_ledger_is_idempotent_and_filters_events_by_tenant_and_task():
    ledger = _ledger()
    first = event()
    ledger.append(first)
    ledger.append(first)
    ledger.append(event(event_id="event-2", org_id="org-2"))

    assert ledger.events_for(principal()) == (first,)
    assert ledger.events_for(principal(), task_id="task-1") == (first,)
    assert ledger.events_for(principal(), task_id="other-task") == ()


def test_ledger_rejects_event_id_reuse_with_different_data():
    ledger = _ledger()
    ledger.append(event())

    with pytest.raises(LedgerConflict):
        ledger.append(
            GovernanceEvent(
                event_id="event-1",
                org_id="org-1",
                event_type="task.failed",
                actor_user_id="user-1",
                decision="deny",
                reason="Task failed.",
                task_id="task-1",
            )
        )


def test_event_payload_is_copied_and_timestamps_require_timezone():
    payload = {"version": 1}
    governance_event = GovernanceEvent(
        org_id="org-1",
        event_type="task.created",
        actor_user_id="user-1",
        decision="allow",
        reason="Task created.",
        payload=payload,
    )
    payload["version"] = 2

    assert governance_event.payload == {"version": 1}

    with pytest.raises(ValueError, match="timezone"):
        GovernanceEvent(
            org_id="org-1",
            event_type="task.created",
            actor_user_id="user-1",
            decision="allow",
            reason="Task created.",
            occurred_at=datetime(2026, 1, 1),
        )


def test_event_payload_is_json_serializable_and_bounded():
    with pytest.raises(ValueError, match="JSON-serializable"):
        GovernanceEvent(
            org_id="org-1",
            event_type="task.created",
            actor_user_id="user-1",
            decision="allow",
            reason="Task created.",
            payload={"invalid": object()},
        )

    with pytest.raises(ValueError, match="maximum size"):
        GovernanceEvent(
            org_id="org-1",
            event_type="task.created",
            actor_user_id="user-1",
            decision="allow",
            reason="Task created.",
            payload={"large": "x" * 66_000},
        )


def test_postgres_governance_adapter_satisfies_repository_contract():
    ledger = _ledger()

    assert isinstance(ledger, GovernanceRepository)


def test_postgres_governance_ledger_is_idempotent_and_tenant_scoped():
    dsn = _dsn()
    first_ledger = _ledger()
    first = event()
    first_ledger.append(first)
    first_ledger.append(first)

    second_ledger = PostgresGovernanceLedger(PostgresControlPlaneStore(dsn))
    assert second_ledger.events_for(principal()) == (first,)
    assert second_ledger.events_for(Principal(user_id="other", org_id="org-2")) == ()
