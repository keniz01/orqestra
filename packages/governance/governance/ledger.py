"""Governance ledger contract and errors (PostgreSQL impl in governed_orchestrator)."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from execution_kernel import Principal

from .models import GovernanceEvent


class LedgerConflict(RuntimeError):
    """Raised when an event ID is reused with different event data."""


@runtime_checkable
class GovernanceLedger(Protocol):
    """Persistence boundary for append-only governance events."""

    def append(self, event: GovernanceEvent) -> None:
        ...

    def events_for(
        self,
        principal: Principal,
        *,
        task_id: str | None = None,
        limit: int | None = None,
    ) -> tuple[GovernanceEvent, ...]:
        ...


GovernanceRepository = GovernanceLedger



