"""PostgreSQL-backed approval repository (Wave 3 3C-F authority path).

Mirrors the deleted in-memory/SQLite stores' semantics: tenant-scoped
reads, separation of duties, optimistic versioning, lazy expiry, and
identifier-only governance events. Tenant isolation is enforced by forced
RLS plus explicit ``org_id`` predicates; a cross-tenant ``get`` for an
existing id raises :class:`ApprovalScopeError` where the row is visible to
the querying role, and :class:`ApprovalNotFound` where RLS hides it.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row

from execution_kernel import Principal, set_tenant_context
from governance import GovernanceEvent

from .models import (
    ApprovalDecision,
    ApprovalRequest,
    ApprovalStatus,
    principal_can_approve,
)
from .store import (
    ApprovalConflict,
    ApprovalNotFound,
    ApprovalScopeError,
    InvalidApprovalDecision,
)

_COLUMNS = (
    "org_id, approval_id, task_id, capability, requester_id, reason, "
    "status, approver_id, expires_at, created_at, decided_at, version"
)


def _aware(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise ValueError("timestamp must include timezone information")
    return value.astimezone(timezone.utc)


def _row_to_request(row: dict[str, Any]) -> ApprovalRequest:
    return ApprovalRequest(
        approval_id=row["approval_id"],
        org_id=row["org_id"],
        task_id=row["task_id"],
        capability=row["capability"],
        requester_id=row["requester_id"],
        reason=row["reason"],
        expires_at=_aware(row["expires_at"]),
        status=ApprovalStatus(str(row["status"])),
        approver_id=row["approver_id"],
        version=int(row["version"]),
        created_at=_aware(row["created_at"]),
        decided_at=_aware(row["decided_at"]) if row["decided_at"] else None,
    )


class PostgresApprovalRepository:
    """ApprovalRepository backed by the ``approval_requests`` table."""

    def __init__(
        self,
        dsn: str,
        *,
        event_sink: Callable[[GovernanceEvent], None] | None = None,
    ) -> None:
        if not dsn.strip():
            raise ValueError("dsn must be a non-empty string")
        self._dsn = dsn
        self._event_sink = event_sink

    def _connect(self):
        return psycopg.connect(self._dsn, row_factory=dict_row)

    def create(
        self,
        requester: Principal,
        *,
        task_id: str,
        capability: str,
        reason: str,
        expires_at: datetime,
    ) -> ApprovalRequest:
        request = ApprovalRequest(
            approval_id=str(uuid4()),
            org_id=requester.org_id,
            task_id=task_id,
            capability=capability,
            requester_id=requester.user_id,
            reason=reason,
            expires_at=expires_at,
        )
        with self._connect() as connection:
            set_tenant_context(connection, request.org_id)
            connection.execute(
                f"INSERT INTO approval_requests ({_COLUMNS}) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                (
                    request.org_id,
                    request.approval_id,
                    request.task_id,
                    request.capability,
                    request.requester_id,
                    request.reason,
                    request.status.value,
                    request.approver_id,
                    _aware(request.expires_at),
                    _aware(request.created_at),
                    _aware(request.decided_at) if request.decided_at else None,
                    request.version,
                ),
            )
        self._emit(
            GovernanceEvent(
                org_id=request.org_id,
                event_type="approval.created",
                actor_user_id=request.requester_id,
                decision="allow",
                reason="Approval request created.",
                task_id=request.task_id,
                approval_id=request.approval_id,
                capability=request.capability,
                payload={"version": request.version},
            )
        )
        return request

    def get(self, principal: Principal, approval_id: str) -> ApprovalRequest:
        with self._connect() as connection:
            set_tenant_context(connection, principal.org_id)
            row = connection.execute(
                f"SELECT {_COLUMNS} FROM approval_requests "
                "WHERE org_id = %s AND approval_id = %s",
                (principal.org_id, approval_id),
            ).fetchone()
            if row is None:
                # Distinguish cross-tenant (visible to this role) from missing.
                other = connection.execute(
                    f"SELECT {_COLUMNS} FROM approval_requests "
                    "WHERE approval_id = %s",
                    (approval_id,),
                ).fetchone()
                if other is not None:
                    raise ApprovalScopeError(
                        "Approval request is not available to this tenant."
                    )
                raise ApprovalNotFound("Approval request was not found.")
        return self._expire_if_needed(_row_to_request(row))

    def list_pending(
        self, principal: Principal, *, limit: int = 20
    ) -> tuple[ApprovalRequest, ...]:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100")
        with self._connect() as connection:
            set_tenant_context(connection, principal.org_id)
            rows = connection.execute(
                f"SELECT {_COLUMNS} FROM approval_requests "
                "WHERE org_id = %s AND status = %s AND expires_at > %s "
                "ORDER BY created_at DESC, approval_id LIMIT %s",
                (
                    principal.org_id,
                    ApprovalStatus.PENDING.value,
                    datetime.now(timezone.utc),
                    limit,
                ),
            ).fetchall()
        return tuple(_row_to_request(row) for row in rows)

    def list_for_task(
        self, principal: Principal, *, task_id: str, capability: str
    ) -> tuple[ApprovalRequest, ...]:
        if not task_id.strip() or not capability.strip():
            raise ValueError("task_id and capability must be non-empty strings")
        with self._connect() as connection:
            set_tenant_context(connection, principal.org_id)
            rows = connection.execute(
                f"SELECT {_COLUMNS} FROM approval_requests "
                "WHERE org_id = %s AND task_id = %s AND capability = %s "
                "ORDER BY created_at DESC, approval_id",
                (principal.org_id, task_id, capability),
            ).fetchall()
        return tuple(_row_to_request(row) for row in rows)

    def decide(
        self,
        approver: Principal,
        approval_id: str,
        decision: ApprovalDecision,
        *,
        expected_version: int,
    ) -> ApprovalRequest:
        request = self.get(approver, approval_id)
        if request.version != expected_version:
            raise ApprovalConflict("Approval request version is stale.")
        if request.status is not ApprovalStatus.PENDING:
            raise InvalidApprovalDecision("Approval request is no longer pending.")
        if not principal_can_approve(approver, request):
            raise ApprovalScopeError("Requester cannot approve their own request.")
        if decision is ApprovalDecision.APPROVE:
            status = ApprovalStatus.APPROVED
        elif decision is ApprovalDecision.REJECT:
            status = ApprovalStatus.REJECTED
        else:
            raise InvalidApprovalDecision("Unsupported approval decision.")
        updated = request.decided(status, approver.user_id)
        self._update(updated, expected_version)
        self._emit(
            GovernanceEvent(
                org_id=updated.org_id,
                event_type="approval.decided",
                actor_user_id=approver.user_id,
                decision=updated.status.value,
                reason="Approval request decided.",
                task_id=updated.task_id,
                approval_id=updated.approval_id,
                capability=updated.capability,
                payload={"version": updated.version},
            )
        )
        return updated

    def is_approved(
        self,
        principal: Principal,
        approval_id: str,
        *,
        task_id: str,
        capability: str,
    ) -> bool:
        request = self.get(principal, approval_id)
        return (
            request.task_id == task_id
            and request.capability == capability
            and request.is_active()
        )

    def _expire_if_needed(self, request: ApprovalRequest) -> ApprovalRequest:
        if (
            request.status is ApprovalStatus.PENDING
            and datetime.now(timezone.utc) >= request.expires_at
        ):
            expired = request.decided(ApprovalStatus.EXPIRED, "system")
            self._update(expired, request.version)
            self._emit(
                GovernanceEvent(
                    org_id=expired.org_id,
                    event_type="approval.expired",
                    actor_user_id="system",
                    decision=expired.status.value,
                    reason="Approval request expired.",
                    task_id=expired.task_id,
                    approval_id=expired.approval_id,
                    capability=expired.capability,
                    payload={"version": expired.version},
                )
            )
            return expired
        return request

    def _update(self, request: ApprovalRequest, expected_version: int) -> None:
        with self._connect() as connection:
            set_tenant_context(connection, request.org_id)
            cursor = connection.execute(
                "UPDATE approval_requests SET status=%s, approver_id=%s, "
                "decided_at=%s, version=%s "
                "WHERE org_id=%s AND approval_id=%s AND version=%s",
                (
                    request.status.value,
                    request.approver_id,
                    _aware(request.decided_at) if request.decided_at else None,
                    request.version,
                    request.org_id,
                    request.approval_id,
                    expected_version,
                ),
            )
            if cursor.rowcount != 1:
                raise ApprovalConflict("Approval request version is stale.")

    def _emit(self, event: GovernanceEvent) -> None:
        if self._event_sink is not None:
            self._event_sink(event)
