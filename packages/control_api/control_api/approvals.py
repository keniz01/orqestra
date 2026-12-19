"""Approval inbox and decision boundary for the control API."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from approval_plane import (
    ApprovalDecision,
    ApprovalRepository,
    ApprovalRequest,
    ApprovalStatus,
)
from execution_kernel import Principal


class ApprovalInboxControl:
    """List pending approvals and record decisions within one tenant."""

    def __init__(self, repository: ApprovalRepository | None) -> None:
        self._repository = repository

    def pending(
        self, principal: Principal, *, limit: int = 20
    ) -> tuple[ApprovalRequest, ...]:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100")
        return self._require().list_pending(principal, limit=limit)

    def decide(
        self,
        principal: Principal,
        approval_id: str,
        decision: str,
        *,
        expected_version: int,
    ) -> ApprovalRequest:
        if not isinstance(approval_id, str) or not approval_id.strip():
            raise ValueError("approval_id must be a non-empty string")
        if (
            isinstance(expected_version, bool)
            or not isinstance(expected_version, int)
            or expected_version < 0
        ):
            raise ValueError("version must be a non-negative integer")
        try:
            parsed = ApprovalDecision(decision)
        except ValueError as exc:
            raise ValueError("decision must be approve or reject") from exc
        return self._require().decide(
            principal,
            approval_id.strip(),
            parsed,
            expected_version=expected_version,
        )

    def _require(self) -> ApprovalRepository:
        if self._repository is None:
            raise RuntimeError("Approval inbox is not configured.")
        return self._repository


class ApprovalCoordinator:
    """Create and verify just-in-time approvals over the approval repository."""

    def __init__(self, repository: ApprovalRepository) -> None:
        self._repository = repository

    def ensure_pending(
        self,
        principal: Principal,
        *,
        task_id: str,
        capability: str,
        reason: str,
        ttl_seconds: int,
    ) -> ApprovalRequest:
        for item in self._repository.list_for_task(
            principal, task_id=task_id, capability=capability
        ):
            if item.status is ApprovalStatus.PENDING and item.expires_at > datetime.now(
                timezone.utc
            ):
                return item
            if item.is_active():
                return item
        return self._repository.create(
            principal,
            task_id=task_id,
            capability=capability,
            reason=reason,
            expires_at=datetime.now(timezone.utc) + timedelta(seconds=ttl_seconds),
        )

    def is_approved(
        self, principal: Principal, *, task_id: str, capability: str
    ) -> bool:
        return any(
            item.is_active()
            for item in self._repository.list_for_task(
                principal, task_id=task_id, capability=capability
            )
        )
