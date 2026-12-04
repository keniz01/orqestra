"""PostgreSQL-backed control-plane state for governed read workflows."""

from __future__ import annotations

import json
import hashlib
from collections.abc import Callable, Iterable, Mapping
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, TypeVar
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from execution_kernel import Principal
from governance import GovernanceEvent, LedgerConflict
from read_workflows import (
    CritiqueState,
    ReadWorkflowReport,
    WorkflowCritique,
    WorkflowResultState,
)
from task_runtime import (
    InvalidTaskTransition,
    PlanStep,
    StepStatus,
    Task,
    TaskConflict,
    TaskNotFound,
    TaskScopeError,
    TaskStatus,
)
from workflow_reliability import (
    Cancellation,
    Checkpoint,
    CheckpointConflict,
    CheckpointNotFound,
    IdempotencyConflict,
    IdempotencyRecord,
    Lease,
    LeaseConflict,
    LeaseNotFound,
    LeaseOwnershipError,
    WorkflowCancelled,
)
from workflow_reliability.contracts import _text

from .report_store import WorkflowReportStore

T = TypeVar("T")
_MIGRATION = Path(__file__).resolve().parents[3] / "migrations" / "001_control_plane.sql"


def _jsonable(value: Any) -> Any:
    try:
        return json.loads(json.dumps(value, separators=(",", ":"), sort_keys=True))
    except (TypeError, ValueError) as exc:
        raise ValueError("Control-plane state must be JSON serializable.") from exc


def _timestamp(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise ValueError("timestamp must include timezone information")
    return value.astimezone(timezone.utc)


def _principal_json(principal: Principal) -> dict[str, Any]:
    return {
        "user_id": principal.user_id,
        "org_id": principal.org_id,
        "roles": sorted(principal.roles),
        "attributes": _jsonable(dict(principal.attributes)),
    }


def _steps_json(steps: tuple[PlanStep, ...]) -> list[dict[str, Any]]:
    return [
        {
            "step_id": step.step_id,
            "capability": step.capability,
            "input": _jsonable(dict(step.input)),
            "status": step.status.value,
        }
        for step in steps
    ]


def _task_from_row(row: Mapping[str, Any]) -> Task:
    principal = row["owner_json"]
    return Task(
        task_id=row["task_id"],
        owner=Principal(
            user_id=principal["user_id"],
            org_id=principal["org_id"],
            roles=frozenset(principal["roles"]),
            attributes=principal["attributes"],
        ),
        goal=row["goal"],
        steps=tuple(
            PlanStep(
                step_id=step["step_id"],
                capability=step["capability"],
                input=step["input"],
                status=StepStatus(step["status"]),
            )
            for step in row["steps_json"]
        ),
        status=TaskStatus(row["status"]),
        version=row["version"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _audit_hash(event: GovernanceEvent, previous_hash: str) -> str:
    payload = {
        "event_id": event.event_id,
        "org_id": event.org_id,
        "event_type": event.event_type,
        "actor_user_id": event.actor_user_id,
        "decision": event.decision,
        "reason": event.reason,
        "task_id": event.task_id,
        "approval_id": event.approval_id,
        "capability": event.capability,
        "payload": _jsonable(dict(event.payload)),
        "occurred_at": _timestamp(event.occurred_at).isoformat(),
        "prev_audit_hash": previous_hash,
    }
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


class PostgresControlPlaneStore:
    """Shared PostgreSQL adapter implementing the orchestrator state contracts."""

    _TRANSITIONS: dict[TaskStatus, frozenset[TaskStatus]] = {
        TaskStatus.PENDING: frozenset({TaskStatus.RUNNING, TaskStatus.CANCELLED}),
        TaskStatus.RUNNING: frozenset(
            {
                TaskStatus.WAITING_APPROVAL,
                TaskStatus.COMPLETED,
                TaskStatus.FAILED,
                TaskStatus.CANCELLED,
            }
        ),
        TaskStatus.WAITING_APPROVAL: frozenset({TaskStatus.RUNNING, TaskStatus.CANCELLED}),
        TaskStatus.FAILED: frozenset({TaskStatus.RUNNING, TaskStatus.CANCELLED}),
        TaskStatus.COMPLETED: frozenset(),
        TaskStatus.CANCELLED: frozenset(),
    }

    def __init__(
        self,
        dsn: str,
        *,
        migration_path: str | Path = _MIGRATION,
        event_sink: Callable[[GovernanceEvent], None] | None = None,
    ) -> None:
        if not dsn.strip():
            raise ValueError("dsn must be a non-empty string")
        self._dsn = dsn
        self._event_sink = event_sink
        self._initialize(Path(migration_path))

    def _connect(self):
        return psycopg.connect(self._dsn, row_factory=dict_row)

    @staticmethod
    def _set_tenant(connection, org_id: str) -> None:
        connection.execute(
            "SELECT set_config('app.org_id', %s, true)",
            (org_id,),
        )

    def _initialize(self, migration_path: Path) -> None:
        migration = migration_path.read_text(encoding="utf-8")
        with self._connect() as connection:
            connection.execute(migration)

    def set_event_sink(self, event_sink: Callable[[GovernanceEvent], None]) -> None:
        self._event_sink = event_sink

    def check_ready(self) -> bool:
        try:
            with self._connect() as connection:
                connection.execute("SELECT 1")
        except psycopg.Error:
            return False
        return True

    def create(
        self,
        principal: Principal,
        goal: str,
        steps: Iterable[PlanStep],
    ) -> Task:
        task = Task(
            task_id=str(uuid4()),
            owner=principal,
            goal=goal,
            steps=tuple(steps),
        )
        with self._connect() as connection:
            self._set_tenant(connection, principal.org_id)
            connection.execute(
                """
                INSERT INTO control_tasks
                    (task_id, org_id, owner_json, goal, steps_json, status, version,
                     created_at, updated_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    task.task_id,
                    principal.org_id,
                    Jsonb(_principal_json(principal)),
                    task.goal,
                    Jsonb(_steps_json(task.steps)),
                    task.status.value,
                    task.version,
                    _timestamp(task.created_at),
                    _timestamp(task.updated_at),
                ),
            )
        self._emit(
            GovernanceEvent(
                org_id=principal.org_id,
                event_type="task.created",
                actor_user_id=principal.user_id,
                decision="allow",
                reason="Task created.",
                task_id=task.task_id,
                payload={"status": task.status.value, "version": task.version},
            )
        )
        return task

    def get_task(self, principal: Principal, task_id: str) -> Task:
        with self._connect() as connection:
            self._set_tenant(connection, principal.org_id)
            row = connection.execute(
                "SELECT * FROM control_tasks WHERE task_id = %s",
                (task_id,),
            ).fetchone()
        if row is None:
            raise TaskNotFound("Task was not found.")
        task = _task_from_row(row)
        if task.owner.org_id != principal.org_id or task.owner.user_id != principal.user_id:
            raise TaskScopeError("Task is not available to this principal.")
        return task

    def transition(
        self,
        principal: Principal,
        task_id: str,
        target: TaskStatus,
        *,
        expected_version: int,
    ) -> Task:
        current = self.get_task(principal, task_id)
        if current.version != expected_version:
            raise TaskConflict("Task version is stale.")
        if target not in self._TRANSITIONS[current.status]:
            raise InvalidTaskTransition(
                f"Cannot transition task from {current.status} to {target}."
            )
        updated = current.with_status(target)
        with self._connect() as connection:
            self._set_tenant(connection, principal.org_id)
            result = connection.execute(
                """
                UPDATE control_tasks
                SET status = %s, version = %s, updated_at = %s
                WHERE task_id = %s AND org_id = %s AND version = %s
                """,
                (
                    updated.status.value,
                    updated.version,
                    _timestamp(updated.updated_at),
                    task_id,
                    principal.org_id,
                    expected_version,
                ),
            )
            if result.rowcount != 1:
                raise TaskConflict("Task version is stale.")
        self._emit(
            GovernanceEvent(
                org_id=principal.org_id,
                event_type="task.transitioned",
                actor_user_id=principal.user_id,
                decision="allow",
                reason="Task status transitioned.",
                task_id=task_id,
                payload={
                    "from_status": current.status.value,
                    "to_status": updated.status.value,
                    "version": updated.version,
                },
            )
        )
        return updated

    def get_lease(
        self,
        org_id: str,
        workflow_id: str,
        *,
        now: datetime | None = None,
    ) -> Lease | None:
        _text("workflow_id", workflow_id)
        current = now or datetime.now(timezone.utc)
        with self._connect() as connection:
            self._set_tenant(connection, org_id)
            row = connection.execute(
                "SELECT * FROM workflow_leases WHERE org_id = %s AND workflow_id = %s",
                (org_id, workflow_id),
            ).fetchone()
            if row is None:
                return None
            if row["expires_at"] <= _timestamp(current):
                connection.execute(
                    "DELETE FROM workflow_leases WHERE org_id = %s AND workflow_id = %s",
                    (org_id, workflow_id),
                )
                return None
        return Lease(
            workflow_id=row["workflow_id"],
            lease_id=row["lease_id"],
            owner_id=row["owner_id"],
            expires_at=row["expires_at"],
            version=row["version"],
        )

    def acquire(
        self,
        org_id: str,
        workflow_id: str,
        owner_id: str,
        ttl: timedelta,
        *,
        now: datetime | None = None,
    ) -> Lease:
        current = now or datetime.now(timezone.utc)
        if ttl <= timedelta(0):
            raise ValueError("ttl must be a positive timedelta")
        lease = Lease(
            workflow_id=workflow_id,
            lease_id=str(uuid4()),
            owner_id=owner_id,
            expires_at=current + ttl,
        )
        try:
            with self._connect() as connection:
                self._set_tenant(connection, org_id)
                connection.execute(
                    "DELETE FROM workflow_leases "
                    "WHERE org_id = %s AND workflow_id = %s AND expires_at <= %s",
                    (org_id, workflow_id, _timestamp(current)),
                )
                connection.execute(
                    """
                    INSERT INTO workflow_leases
                        (org_id, workflow_id, lease_id, owner_id, expires_at, version)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    """,
                    (
                        org_id,
                        lease.workflow_id,
                        lease.lease_id,
                        lease.owner_id,
                        _timestamp(lease.expires_at),
                        lease.version,
                    ),
                )
        except psycopg.errors.UniqueViolation as exc:
            raise LeaseConflict("Workflow already has an active lease.") from exc
        return lease

    def renew(
        self,
        org_id: str,
        workflow_id: str,
        lease_id: str,
        owner_id: str,
        ttl: timedelta,
        *,
        now: datetime | None = None,
    ) -> Lease:
        current = now or datetime.now(timezone.utc)
        lease = self._owned_lease(org_id, workflow_id, lease_id, owner_id, current)
        if ttl <= timedelta(0):
            raise ValueError("ttl must be a positive timedelta")
        updated = Lease(
            workflow_id=workflow_id,
            lease_id=lease.lease_id,
            owner_id=lease.owner_id,
            expires_at=current + ttl,
            version=lease.version + 1,
        )
        with self._connect() as connection:
            self._set_tenant(connection, org_id)
            result = connection.execute(
                """
                UPDATE workflow_leases
                SET expires_at = %s, version = %s
                WHERE org_id = %s AND workflow_id = %s AND lease_id = %s
                  AND owner_id = %s AND version = %s
                """,
                (
                    _timestamp(updated.expires_at),
                    updated.version,
                    org_id,
                    workflow_id,
                    lease_id,
                    owner_id,
                    lease.version,
                ),
            )
            if result.rowcount != 1:
                raise LeaseOwnershipError("Lease ownership is stale or invalid.")
        return updated

    def release(
        self,
        org_id: str,
        workflow_id: str,
        lease_id: str,
        owner_id: str,
        *,
        now: datetime | None = None,
    ) -> None:
        self._owned_lease(
            org_id,
            workflow_id,
            lease_id,
            owner_id,
            now or datetime.now(timezone.utc),
        )
        with self._connect() as connection:
            self._set_tenant(connection, org_id)
            connection.execute(
                "DELETE FROM workflow_leases WHERE org_id = %s AND workflow_id = %s",
                (org_id, workflow_id),
            )

    def _owned_lease(
        self,
        org_id: str,
        workflow_id: str,
        lease_id: str,
        owner_id: str,
        now: datetime,
    ) -> Lease:
        lease = self.get_lease(org_id, workflow_id, now=now)
        if lease is None:
            raise LeaseNotFound("Workflow lease was not found or has expired.")
        if lease.lease_id != lease_id or lease.owner_id != owner_id:
            raise LeaseOwnershipError("Lease ownership is stale or invalid.")
        return lease

    def get_idempotency(self, org_id: str, key: str) -> IdempotencyRecord | None:
        _text("key", key)
        with self._connect() as connection:
            self._set_tenant(connection, org_id)
            row = connection.execute(
                "SELECT * FROM workflow_idempotency WHERE org_id = %s AND key = %s",
                (org_id, key),
            ).fetchone()
        if row is None:
            return None
        return IdempotencyRecord(
            key=row["key"],
            request_hash=row["request_hash"],
            response=row["response_json"],
            created_at=row["created_at"],
        )

    def execute(
        self,
        org_id: str,
        key: str,
        request_hash: str,
        operation: Callable[[], T],
    ) -> T:
        _text("key", key)
        _text("request_hash", request_hash, max_length=512)
        existing = self.get_idempotency(org_id, key)
        if existing is not None:
            if existing.request_hash != request_hash:
                raise IdempotencyConflict("Idempotency key has a different request.")
            return deepcopy(existing.response)
        response = operation()
        record = IdempotencyRecord(key=key, request_hash=request_hash, response=response)
        try:
            with self._connect() as connection:
                self._set_tenant(connection, org_id)
                connection.execute(
                    """
                    INSERT INTO workflow_idempotency
                        (org_id, key, request_hash, response_json, created_at)
                    VALUES (%s, %s, %s, %s, %s)
                    """,
                    (
                        org_id,
                        key,
                        request_hash,
                        Jsonb(_jsonable(response)),
                        _timestamp(record.created_at),
                    ),
                )
        except psycopg.errors.UniqueViolation:
            existing = self.get_idempotency(org_id, key)
            if existing is None or existing.request_hash != request_hash:
                raise IdempotencyConflict("Idempotency key has a different request.")
            return deepcopy(existing.response)
        return deepcopy(response)

    def request_cancellation(
        self,
        org_id: str,
        workflow_id: str,
        reason: str = "Cancellation requested.",
        *,
        now: datetime | None = None,
    ) -> Cancellation:
        _text("workflow_id", workflow_id)
        existing = self.get_cancellation(org_id, workflow_id)
        if existing is not None:
            return existing
        cancellation = Cancellation(
            workflow_id=workflow_id,
            reason=reason,
            requested_at=now or datetime.now(timezone.utc),
        )
        try:
            with self._connect() as connection:
                self._set_tenant(connection, org_id)
                connection.execute(
                    """
                    INSERT INTO workflow_cancellations
                        (org_id, workflow_id, reason, requested_at, version)
                    VALUES (%s, %s, %s, %s, %s)
                    """,
                    (
                        org_id,
                        workflow_id,
                        cancellation.reason,
                        _timestamp(cancellation.requested_at),
                        cancellation.version,
                    ),
                )
        except psycopg.errors.UniqueViolation:
            return self.get_cancellation(org_id, workflow_id) or cancellation
        return cancellation

    def get_cancellation(self, org_id: str, workflow_id: str) -> Cancellation | None:
        _text("workflow_id", workflow_id)
        with self._connect() as connection:
            self._set_tenant(connection, org_id)
            row = connection.execute(
                "SELECT * FROM workflow_cancellations "
                "WHERE org_id = %s AND workflow_id = %s",
                (org_id, workflow_id),
            ).fetchone()
        if row is None:
            return None
        return Cancellation(
            workflow_id=row["workflow_id"],
            reason=row["reason"],
            requested_at=row["requested_at"],
            version=row["version"],
        )

    def raise_if_cancelled(self, org_id: str, workflow_id: str) -> None:
        if self.get_cancellation(org_id, workflow_id) is not None:
            raise WorkflowCancelled("Workflow cancellation was requested.")

    def latest(self, org_id: str, workflow_id: str) -> Checkpoint | None:
        _text("workflow_id", workflow_id)
        with self._connect() as connection:
            self._set_tenant(connection, org_id)
            row = connection.execute(
                """
                SELECT * FROM workflow_checkpoints
                WHERE org_id = %s AND workflow_id = %s
                ORDER BY version DESC LIMIT 1
                """,
                (org_id, workflow_id),
            ).fetchone()
        return _checkpoint_from_row(row) if row is not None else None

    def save_checkpoint(
        self,
        org_id: str,
        workflow_id: str,
        state: Mapping[str, Any],
        *,
        expected_version: int = 0,
        checkpoint_id: str | None = None,
        now: datetime | None = None,
    ) -> Checkpoint:
        current = self.latest(org_id, workflow_id)
        current_version = current.version if current is not None else 0
        if current_version != expected_version:
            raise CheckpointConflict("Checkpoint version is stale.")
        checkpoint = Checkpoint(
            workflow_id=workflow_id,
            checkpoint_id=checkpoint_id or uuid4().hex,
            version=current_version + 1,
            state=deepcopy(dict(state)),
            created_at=now or datetime.now(timezone.utc),
        )
        try:
            with self._connect() as connection:
                self._set_tenant(connection, org_id)
                connection.execute(
                    """
                    INSERT INTO workflow_checkpoints
                        (org_id, workflow_id, version, checkpoint_id, state_json, created_at)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    """,
                    (
                        org_id,
                        workflow_id,
                        checkpoint.version,
                        checkpoint.checkpoint_id,
                        Jsonb(_jsonable(checkpoint.state)),
                        _timestamp(checkpoint.created_at),
                    ),
                )
        except psycopg.errors.UniqueViolation as exc:
            raise CheckpointConflict("Checkpoint version is stale.") from exc
        return deepcopy(checkpoint)

    def get_checkpoint(
        self,
        org_id: str,
        workflow_id: str,
        version: int | None = None,
    ) -> Checkpoint:
        _text("workflow_id", workflow_id)
        with self._connect() as connection:
            self._set_tenant(connection, org_id)
            if version is None:
                row = connection.execute(
                    """
                    SELECT * FROM workflow_checkpoints
                    WHERE org_id = %s AND workflow_id = %s
                    ORDER BY version DESC LIMIT 1
                    """,
                    (org_id, workflow_id),
                ).fetchone()
            else:
                row = connection.execute(
                    """
                    SELECT * FROM workflow_checkpoints
                    WHERE org_id = %s AND workflow_id = %s AND version = %s
                    """,
                    (org_id, workflow_id, version),
                ).fetchone()
        if row is None:
            raise CheckpointNotFound("Workflow checkpoint was not found.")
        return _checkpoint_from_row(row)

    def append(self, event: GovernanceEvent) -> None:
        try:
            with self._connect() as connection:
                self._set_tenant(connection, event.org_id)
                connection.execute(
                    "SELECT pg_advisory_xact_lock(hashtext(%s))",
                    (f"orqestra:audit:{event.org_id}",),
                )
                previous = connection.execute(
                    """
                    SELECT audit_hash FROM governance_events
                    WHERE org_id = %s
                    ORDER BY sequence DESC
                    LIMIT 1
                    FOR UPDATE
                    """,
                    (event.org_id,),
                ).fetchone()
                previous_hash = str(previous["audit_hash"]) if previous else ""
                connection.execute(
                    """
                    INSERT INTO governance_events
                        (event_id, org_id, event_type, actor_user_id, decision, reason,
                         task_id, approval_id, capability, payload_json, occurred_at,
                         prev_audit_hash, audit_hash)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        event.event_id,
                        event.org_id,
                        event.event_type,
                        event.actor_user_id,
                        event.decision,
                        event.reason,
                        event.task_id,
                        event.approval_id,
                        event.capability,
                        Jsonb(_jsonable(dict(event.payload))),
                        _timestamp(event.occurred_at),
                        previous_hash,
                        _audit_hash(event, previous_hash),
                    ),
                )
        except psycopg.errors.UniqueViolation:
            with self._connect() as connection:
                self._set_tenant(connection, event.org_id)
                row = connection.execute(
                    "SELECT * FROM governance_events WHERE event_id = %s",
                    (event.event_id,),
                ).fetchone()
            if row is None or _event_from_row(row) != event:
                raise LedgerConflict("Event ID is already bound to different data.")

    def verify_audit_chain(self, principal: Principal) -> None:
        """Raise when a tenant's persisted audit chain is broken or tampered with."""

        with self._connect() as connection:
            self._set_tenant(connection, principal.org_id)
            rows = connection.execute(
                """
                SELECT * FROM governance_events
                WHERE org_id = %s
                ORDER BY sequence
                """,
                (principal.org_id,),
            ).fetchall()

        previous_hash = ""
        for row in rows:
            event = _event_from_row(row)
            if (
                row["prev_audit_hash"] != previous_hash
                or row["audit_hash"] != _audit_hash(event, previous_hash)
            ):
                raise LedgerConflict("Audit hash chain verification failed.")
            previous_hash = row["audit_hash"]

    def events_for(
        self,
        principal: Principal,
        *,
        task_id: str | None = None,
    ) -> tuple[GovernanceEvent, ...]:
        if task_id is not None and not task_id.strip():
            raise ValueError("task_id must not be empty when provided")
        query = """
            SELECT * FROM governance_events
            WHERE org_id = %s
        """
        params: list[Any] = [principal.org_id]
        if task_id is not None:
            query += " AND task_id = %s"
            params.append(task_id)
        query += " ORDER BY sequence"
        with self._connect() as connection:
            self._set_tenant(connection, principal.org_id)
            rows = connection.execute(query, tuple(params)).fetchall()
        return tuple(_event_from_row(row) for row in rows)

    def save_report(self, org_id: str, report: ReadWorkflowReport) -> None:
        with self._connect() as connection:
            self._set_tenant(connection, org_id)
            connection.execute(
                """
                INSERT INTO workflow_reports (org_id, trace_id, report_json)
                VALUES (%s, %s, %s)
                ON CONFLICT (org_id, trace_id) DO UPDATE SET report_json = excluded.report_json
                """,
                (org_id, report.trace_id, Jsonb(_report_json(report))),
            )

    def get_report(self, org_id: str, trace_id: str) -> ReadWorkflowReport | None:
        with self._connect() as connection:
            self._set_tenant(connection, org_id)
            row = connection.execute(
                """
                SELECT report_json FROM workflow_reports
                WHERE org_id = %s AND trace_id = %s
                """,
                (org_id, trace_id),
            ).fetchone()
        return _report_from_json(row["report_json"]) if row is not None else None

    def list_reports(
        self, org_id: str, *, limit: int = 20
    ) -> tuple[ReadWorkflowReport, ...]:
        if limit < 1:
            raise ValueError("limit must be positive")
        with self._connect() as connection:
            self._set_tenant(connection, org_id)
            rows = connection.execute(
                """
                SELECT report_json FROM workflow_reports
                WHERE org_id = %s
                ORDER BY trace_id DESC
                LIMIT %s
                """,
                (org_id, limit),
            ).fetchall()
        return tuple(_report_from_json(row["report_json"]) for row in rows)

    def _emit(self, event: GovernanceEvent) -> None:
        if self._event_sink is not None:
            self._event_sink(event)


class PostgresTaskRepository:
    def __init__(self, store: PostgresControlPlaneStore) -> None:
        self._store = store

    def create(self, principal: Principal, goal: str, steps: Iterable[PlanStep]) -> Task:
        return self._store.create(principal, goal, steps)

    def get(self, principal: Principal, task_id: str) -> Task:
        return self._store.get_task(principal, task_id)

    def transition(
        self,
        principal: Principal,
        task_id: str,
        target: TaskStatus,
        *,
        expected_version: int,
    ) -> Task:
        return self._store.transition(
            principal,
            task_id,
            target,
            expected_version=expected_version,
        )


class PostgresLeaseStore:
    def __init__(self, store: PostgresControlPlaneStore) -> None:
        self._store = store

    def get(
        self,
        org_id: str,
        workflow_id: str,
        *,
        now: datetime | None = None,
    ) -> Lease | None:
        return self._store.get_lease(org_id, workflow_id, now=now)

    def acquire(
        self,
        org_id: str,
        workflow_id: str,
        owner_id: str,
        ttl: timedelta,
        *,
        now=None,
    ) -> Lease:
        return self._store.acquire(org_id, workflow_id, owner_id, ttl, now=now)

    def renew(
        self,
        org_id: str,
        workflow_id: str,
        lease_id: str,
        owner_id: str,
        ttl: timedelta,
        *,
        now=None,
    ) -> Lease:
        return self._store.renew(
            org_id,
            workflow_id,
            lease_id,
            owner_id,
            ttl,
            now=now,
        )

    def release(
        self,
        org_id: str,
        workflow_id: str,
        lease_id: str,
        owner_id: str,
        *,
        now=None,
    ) -> None:
        self._store.release(org_id, workflow_id, lease_id, owner_id, now=now)


class PostgresCheckpointStore:
    def __init__(self, store: PostgresControlPlaneStore) -> None:
        self._store = store

    def latest(self, org_id: str, workflow_id: str) -> Checkpoint | None:
        return self._store.latest(org_id, workflow_id)

    def save(
        self,
        org_id: str,
        workflow_id: str,
        state: Mapping[str, Any],
        *,
        expected_version=0,
        checkpoint_id=None,
        now=None,
    ) -> Checkpoint:
        return self._store.save_checkpoint(
            org_id,
            workflow_id,
            state,
            expected_version=expected_version,
            checkpoint_id=checkpoint_id,
            now=now,
        )


class PostgresCancellationStore:
    def __init__(self, store: PostgresControlPlaneStore) -> None:
        self._store = store

    def request(
        self,
        org_id: str,
        workflow_id: str,
        reason="Cancellation requested.",
        *,
        now=None,
    ) -> Cancellation:
        return self._store.request_cancellation(org_id, workflow_id, reason, now=now)

    def get(self, org_id: str, workflow_id: str) -> Cancellation | None:
        return self._store.get_cancellation(org_id, workflow_id)

    def raise_if_cancelled(self, org_id: str, workflow_id: str) -> None:
        self._store.raise_if_cancelled(org_id, workflow_id)


class PostgresIdempotencyStore:
    def __init__(self, store: PostgresControlPlaneStore) -> None:
        self._store = store

    def get(self, org_id: str, key: str) -> IdempotencyRecord | None:
        return self._store.get_idempotency(org_id, key)

    def execute(
        self,
        org_id: str,
        key: str,
        request_hash: str,
        operation: Callable[[], T],
    ) -> T:
        return self._store.execute(org_id, key, request_hash, operation)


class PostgresGovernanceLedger:
    def __init__(self, store: PostgresControlPlaneStore) -> None:
        self._store = store

    def append(self, event: GovernanceEvent) -> None:
        self._store.append(event)

    def events_for(self, principal: Principal, *, task_id: str | None = None) -> tuple[GovernanceEvent, ...]:
        return self._store.events_for(principal, task_id=task_id)


class PostgresWorkflowReportStore:
    def __init__(self, store: PostgresControlPlaneStore) -> None:
        self._store = store

    def save(self, org_id: str, report: ReadWorkflowReport) -> None:
        self._store.save_report(org_id, report)

    def get(self, org_id: str, trace_id: str) -> ReadWorkflowReport | None:
        return self._store.get_report(org_id, trace_id)

    def list(
        self, org_id: str, *, limit: int = 20
    ) -> tuple[ReadWorkflowReport, ...]:
        return self._store.list_reports(org_id, limit=limit)


def _checkpoint_from_row(row: Mapping[str, Any]) -> Checkpoint:
    return Checkpoint(
        workflow_id=row["workflow_id"],
        checkpoint_id=row["checkpoint_id"],
        version=row["version"],
        state=row["state_json"],
        created_at=row["created_at"],
    )


def _event_from_row(row: Mapping[str, Any]) -> GovernanceEvent:
    return GovernanceEvent(
        org_id=row["org_id"],
        event_type=row["event_type"],
        actor_user_id=row["actor_user_id"],
        decision=row["decision"],
        reason=row["reason"],
        task_id=row["task_id"],
        approval_id=row["approval_id"],
        capability=row["capability"],
        payload=row["payload_json"],
        event_id=row["event_id"],
        occurred_at=row["occurred_at"],
    )


def _report_json(report: ReadWorkflowReport) -> dict[str, Any]:
    return {
        "goal": report.goal,
        "state": report.state.value,
        "values": _jsonable(report.values),
        "citations": list(report.citations),
        "query_hashes": list(report.query_hashes),
        "confidence": report.confidence,
        "trace_id": report.trace_id,
        "critique": (
            {
                "state": report.critique.state.value,
                "reason": report.critique.reason,
                "confidence": report.critique.confidence,
            }
            if report.critique is not None
            else None
        ),
    }


def _report_from_json(payload: Mapping[str, Any]) -> ReadWorkflowReport:
    critique = payload.get("critique")
    return ReadWorkflowReport(
        goal=payload["goal"],
        state=WorkflowResultState(payload["state"]),
        values=payload["values"],
        citations=tuple(payload["citations"]),
        query_hashes=tuple(payload["query_hashes"]),
        confidence=payload["confidence"],
        trace_id=payload["trace_id"],
        critique=(
            WorkflowCritique(
                state=CritiqueState(critique["state"]),
                reason=critique["reason"],
                confidence=critique["confidence"],
            )
            if critique is not None
            else None
        ),
    )
