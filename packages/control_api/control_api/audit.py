"""Durable adapters for execution-kernel audit events."""

from __future__ import annotations

from typing import Protocol

from execution_kernel import AuditEvent
from governance import GovernanceEvent


class GovernanceEventAppender(Protocol):
    """Durable sink for tenant-scoped governance events."""

    def append(self, event: GovernanceEvent) -> None:
        ...


def persist_kernel_audit(
    control_store: GovernanceEventAppender,
    event: AuditEvent,
) -> None:
    """Persist kernel security events in the durable governance ledger."""

    payload = dict(event.payload)
    payload.update(
        {
            "database_id": event.database_id,
            "query_hash": event.query_hash,
            "agent_id": event.agent_id,
            "occurred_at": event.occurred_at.isoformat(),
        }
    )
    control_store.append(
        GovernanceEvent(
            org_id=event.org_id,
            event_type=f"kernel.{event.event_type}",
            actor_user_id=event.user_id,
            decision=event.decision,
            reason=event.reason,
            task_id=event.task_id,
            capability=event.capability,
            payload=payload,
            occurred_at=event.occurred_at,
        )
    )
