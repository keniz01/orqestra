"""Tenant-scoped memory retention and deletion with governance audit."""

from __future__ import annotations

from typing import Protocol

from execution_kernel import Principal
from governance import GovernanceEvent, GovernanceEventAppender


class MemoryLifecycleStore(Protocol):
    """Store surface required for auditable lifecycle actions."""

    def delete(self, principal: Principal, memory_id: str, *, scope_id: str) -> None:
        ...

    def purge_expired(self, principal: Principal, *, scope_id: str) -> int:
        ...


class MemoryLifecycleService:
    """Run tenant-scoped deletion and retention purge with audit coverage.

    The audit sink is mandatory: a lifecycle action that cannot be recorded
    fails closed. Audit payloads carry identifiers and counts only, never
    record content.
    """

    def __init__(
        self,
        store: MemoryLifecycleStore,
        *,
        audit_sink: GovernanceEventAppender,
    ) -> None:
        if store is None:
            raise ValueError("store is required")
        if audit_sink is None:
            raise ValueError("audit_sink is required")
        self._store = store
        self._audit_sink = audit_sink

    def delete(self, principal: Principal, memory_id: str, *, scope_id: str) -> None:
        self._store.delete(principal, memory_id, scope_id=scope_id)
        self._audit_sink.append(
            GovernanceEvent(
                org_id=principal.org_id,
                event_type="memory.record.deleted",
                actor_user_id=principal.user_id,
                decision="allow",
                reason="Memory record deleted by tenant-scoped lifecycle action.",
                capability="memory.delete",
                payload={"memory_id": memory_id, "scope_id": scope_id},
            )
        )

    def purge_expired(self, principal: Principal, *, scope_id: str) -> int:
        purged = self._store.purge_expired(principal, scope_id=scope_id)
        if purged:
            self._audit_sink.append(
                GovernanceEvent(
                    org_id=principal.org_id,
                    event_type="memory.retention.purged",
                    actor_user_id=principal.user_id,
                    decision="allow",
                    reason="Expired memory records purged by retention policy.",
                    capability="memory.purge_expired",
                    payload={"scope_id": scope_id, "records": purged},
                )
            )
        return purged
