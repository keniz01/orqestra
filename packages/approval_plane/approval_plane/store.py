"""Approval repository contract and errors (PostgreSQL impl in postgres_store)."""

from __future__ import annotations

from datetime import datetime
from typing import Protocol, runtime_checkable

from execution_kernel import Principal

from .models import ApprovalDecision, ApprovalRequest


class ApprovalNotFound(LookupError):
    """Raised when an approval request does not exist."""


class ApprovalScopeError(PermissionError):
    """Raised when a principal crosses an approval tenant boundary."""


class ApprovalConflict(RuntimeError):
    """Raised when an approval request version is stale."""


class InvalidApprovalDecision(ValueError):
    """Raised when an approval cannot be decided."""


@runtime_checkable
class ApprovalRepository(Protocol):
    """Persistence boundary for tenant-scoped approval authority."""

    def create(
        self,
        requester: Principal,
        *,
        task_id: str,
        capability: str,
        reason: str,
        expires_at: datetime,
    ) -> ApprovalRequest:
        ...

    def get(self, principal: Principal, approval_id: str) -> ApprovalRequest:
        ...

    def list_pending(
        self, principal: Principal, *, limit: int = 20
    ) -> tuple[ApprovalRequest, ...]:
        ...

    def list_for_task(
        self, principal: Principal, *, task_id: str, capability: str
    ) -> tuple[ApprovalRequest, ...]:
        ...

    def decide(
        self,
        approver: Principal,
        approval_id: str,
        decision: ApprovalDecision,
        *,
        expected_version: int,
    ) -> ApprovalRequest:
        ...

    def is_approved(
        self,
        principal: Principal,
        approval_id: str,
        *,
        task_id: str,
        capability: str,
    ) -> bool:
        ...




