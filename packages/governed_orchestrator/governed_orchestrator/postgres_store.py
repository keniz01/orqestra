"""PostgreSQL-backed control-plane state for governed read workflows."""

from __future__ import annotations

import json
import hashlib
from collections.abc import Callable, Iterable, Mapping
from copy import deepcopy
from datetime import date, datetime, time, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, TypeVar
from uuid import UUID, uuid4

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from execution_kernel import (
    AgentIdentity,
    DirectoryConflict,
    DirectoryGroup,
    DirectoryUser,
    Principal,
    set_tenant_context,
)
from governance import GovernanceEvent, LedgerConflict
from read_workflows import (
    CritiqueState,
    ReadWorkflowReport,
    WorkflowCritique,
    WorkflowResultState,
)
from read_workflows.serialization import (
    deserialize_evidence,
    deserialize_plan_provenance,
    serialize_evidence,
    serialize_plan_provenance,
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
from temporal_workflows.contracts import IdempotencyConflict, IdempotencyRecord


def _text(name: str, value: str, *, max_length: int = 256) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    if len(value) > max_length:
        raise ValueError(f"{name} exceeds the maximum length")
    if any(ord(character) < 32 or ord(character) == 127 for character in value):
        raise ValueError(f"{name} must not contain control characters")
    return value


T = TypeVar("T")
_MIGRATION = Path(__file__).resolve().parents[3] / "migrations" / "001_control_plane.sql"


def _json_default(value: Any) -> Any:
    if isinstance(value, (datetime, date, time, Decimal, UUID)):
        return str(value)
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).hex()
    raise TypeError(
        f"Object of type {type(value).__name__} is not JSON serializable"
    )


def _jsonable(value: Any) -> Any:
    try:
        return json.loads(
            json.dumps(
                value,
                separators=(",", ":"),
                sort_keys=True,
                default=_json_default,
            )
        )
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

    def _initialize(self, migration_path: Path) -> None:
        # Apply the migration chain in filename order (001, 002, 003, ...).
        paths = sorted(migration_path.parent.glob("00*.sql"))
        if migration_path not in paths:
            paths = [migration_path, *paths]
        with self._connect() as connection:
            # Control and worker processes initialize concurrently; serialize
            # the chain so CREATE EXTENSION IF NOT EXISTS cannot race.
            connection.execute(
                "SELECT pg_advisory_xact_lock("
                "hashtext('orqestra-schema-migrations'))"
            )
            for path in paths:
                connection.execute(path.read_text(encoding="utf-8"))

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
            set_tenant_context(connection, principal.org_id)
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
            set_tenant_context(connection, principal.org_id)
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
            set_tenant_context(connection, principal.org_id)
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






    def get_idempotency(self, org_id: str, key: str) -> IdempotencyRecord | None:
        _text("key", key)
        with self._connect() as connection:
            set_tenant_context(connection, org_id)
            row = connection.execute(
                "SELECT * FROM temporal_step_results WHERE org_id = %s AND key = %s",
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
                set_tenant_context(connection, org_id)
                connection.execute(
                    """
                    INSERT INTO temporal_step_results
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







    def append(self, event: GovernanceEvent) -> None:
        try:
            with self._connect() as connection:
                set_tenant_context(connection, event.org_id)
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
                set_tenant_context(connection, event.org_id)
                row = connection.execute(
                    "SELECT * FROM governance_events WHERE event_id = %s",
                    (event.event_id,),
                ).fetchone()
            if row is None or _event_from_row(row) != event:
                raise LedgerConflict("Event ID is already bound to different data.")

    def verify_audit_chain(self, principal: Principal) -> None:
        """Raise when a tenant's persisted audit chain is broken or tampered with."""

        with self._connect() as connection:
            set_tenant_context(connection, principal.org_id)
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
        limit: int | None = None,
    ) -> tuple[GovernanceEvent, ...]:
        if task_id is not None and not task_id.strip():
            raise ValueError("task_id must not be empty when provided")
        if limit is not None and limit < 1:
            raise ValueError("limit must be positive when provided")
        query = """
            SELECT * FROM governance_events
            WHERE org_id = %s
        """
        params: list[Any] = [principal.org_id]
        if task_id is not None:
            query += " AND task_id = %s"
            params.append(task_id)
        if limit is None:
            query += " ORDER BY sequence"
        else:
            query += " ORDER BY sequence DESC LIMIT %s"
            params.append(limit)
        with self._connect() as connection:
            set_tenant_context(connection, principal.org_id)
            rows = connection.execute(query, tuple(params)).fetchall()
        if limit is not None:
            rows = rows[::-1]
        return tuple(_event_from_row(row) for row in rows)

    def save_report(self, org_id: str, report: ReadWorkflowReport) -> None:
        with self._connect() as connection:
            set_tenant_context(connection, org_id)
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
            set_tenant_context(connection, org_id)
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
            set_tenant_context(connection, org_id)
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

    def save_agent(self, org_id: str, agent: AgentIdentity) -> AgentIdentity:
        if agent.org_id != org_id:
            raise PermissionError("Agent identity belongs to another tenant.")
        with self._connect() as connection:
            set_tenant_context(connection, org_id)
            connection.execute(
                """
                INSERT INTO agent_identities (
                    org_id, agent_id, owner_user_id, allowed_capabilities,
                    status, revoked_at
                ) VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (org_id, agent_id) DO UPDATE SET
                    owner_user_id = excluded.owner_user_id,
                    allowed_capabilities = excluded.allowed_capabilities,
                    status = excluded.status,
                    revoked_at = excluded.revoked_at
                """,
                (
                    org_id,
                    agent.agent_id,
                    agent.owner_user_id,
                    Jsonb(sorted(agent.allowed_capabilities)),
                    "active" if agent.active else "revoked",
                    None if agent.active else datetime.now(timezone.utc),
                ),
            )
        return agent

    def get_agent(self, org_id: str, agent_id: str) -> AgentIdentity | None:
        with self._connect() as connection:
            set_tenant_context(connection, org_id)
            row = connection.execute(
                """
                SELECT org_id, agent_id, owner_user_id, allowed_capabilities,
                       status
                FROM agent_identities
                WHERE org_id = %s AND agent_id = %s
                """,
                (org_id, agent_id),
            ).fetchone()
        return _agent_from_row(row) if row is not None else None

    def revoke_agent(self, org_id: str, agent_id: str) -> AgentIdentity:
        with self._connect() as connection:
            set_tenant_context(connection, org_id)
            row = connection.execute(
                """
                UPDATE agent_identities
                SET status = 'revoked', revoked_at = now()
                WHERE org_id = %s AND agent_id = %s
                RETURNING org_id, agent_id, owner_user_id, allowed_capabilities,
                          status
                """,
                (org_id, agent_id),
            ).fetchone()
        if row is None:
            raise LookupError("Agent identity was not found.")
        return _agent_from_row(row)

    def get_directory_user(self, org_id: str, user_id: str) -> DirectoryUser | None:
        with self._connect() as connection:
            set_tenant_context(connection, org_id)
            row = connection.execute(
                """
                SELECT org_id, user_id, user_name, active, version,
                       created_at, updated_at
                FROM directory_users
                WHERE org_id = %s AND user_id = %s
                """,
                (org_id, user_id),
            ).fetchone()
        return _directory_user_from_row(row) if row is not None else None

    def list_directory_users(
        self,
        org_id: str,
        *,
        user_name: str | None = None,
        start_index: int = 1,
        count: int = 100,
    ) -> tuple[tuple[DirectoryUser, ...], int]:
        if start_index < 1:
            raise ValueError("start_index must be positive")
        if not 0 <= count <= 100:
            raise ValueError("count must be between 0 and 100")
        condition = "org_id = %s"
        parameters: list[object] = [org_id]
        if user_name is not None:
            condition += " AND user_name = %s"
            parameters.append(user_name)
        with self._connect() as connection:
            set_tenant_context(connection, org_id)
            total_row = connection.execute(
                f"SELECT count(*) AS total FROM directory_users WHERE {condition}",
                parameters,
            ).fetchone()
            rows = connection.execute(
                f"""
                SELECT org_id, user_id, user_name, active, version,
                       created_at, updated_at
                FROM directory_users
                WHERE {condition}
                ORDER BY user_name, user_id
                OFFSET %s LIMIT %s
                """,
                [*parameters, start_index - 1, count],
            ).fetchall()
        total = int(total_row["total"]) if total_row is not None else 0
        return tuple(_directory_user_from_row(row) for row in rows), total

    def upsert_directory_user(
        self,
        org_id: str,
        *,
        user_id: str,
        user_name: str,
        active: bool,
    ) -> DirectoryUser:
        with self._connect() as connection:
            set_tenant_context(connection, org_id)
            try:
                row = connection.execute(
                    """
                    INSERT INTO directory_users (org_id, user_id, user_name, active)
                    VALUES (%s, %s, %s, %s)
                    ON CONFLICT (org_id, user_id) DO UPDATE SET
                        user_name = excluded.user_name,
                        active = excluded.active,
                        version = directory_users.version + 1,
                        updated_at = now()
                    RETURNING org_id, user_id, user_name, active, version,
                              created_at, updated_at
                    """,
                    (org_id, user_id, user_name, active),
                ).fetchone()
            except psycopg.errors.UniqueViolation as exc:
                raise DirectoryConflict(
                    "Directory user name is already in use."
                ) from exc
        if row is None:
            raise LookupError("Directory user was not persisted.")
        return _directory_user_from_row(row)

    def get_directory_group(self, org_id: str, group_id: str) -> DirectoryGroup | None:
        with self._connect() as connection:
            set_tenant_context(connection, org_id)
            row = connection.execute(
                """
                SELECT g.org_id, g.group_id, g.display_name, g.active, g.version,
                       g.created_at, g.updated_at,
                       COALESCE(
                           array_agg(m.user_id ORDER BY m.user_id)
                               FILTER (WHERE m.user_id IS NOT NULL),
                           ARRAY[]::text[]
                       ) AS member_user_ids
                FROM directory_groups g
                LEFT JOIN directory_group_members m
                    ON m.org_id = g.org_id AND m.group_id = g.group_id
                WHERE g.org_id = %s AND g.group_id = %s
                GROUP BY g.org_id, g.group_id
                """,
                (org_id, group_id),
            ).fetchone()
        return _directory_group_from_row(row) if row is not None else None

    def list_directory_groups(
        self,
        org_id: str,
        *,
        display_name: str | None = None,
        start_index: int = 1,
        count: int = 100,
    ) -> tuple[tuple[DirectoryGroup, ...], int]:
        if start_index < 1:
            raise ValueError("start_index must be positive")
        if not 0 <= count <= 100:
            raise ValueError("count must be between 0 and 100")
        condition = "g.org_id = %s"
        parameters: list[object] = [org_id]
        if display_name is not None:
            condition += " AND g.display_name = %s"
            parameters.append(display_name)
        with self._connect() as connection:
            set_tenant_context(connection, org_id)
            total_row = connection.execute(
                f"SELECT count(*) AS total FROM directory_groups g WHERE {condition}",
                parameters,
            ).fetchone()
            rows = connection.execute(
                f"""
                SELECT g.org_id, g.group_id, g.display_name, g.active, g.version,
                       g.created_at, g.updated_at,
                       COALESCE(
                           array_agg(m.user_id ORDER BY m.user_id)
                               FILTER (WHERE m.user_id IS NOT NULL),
                           ARRAY[]::text[]
                       ) AS member_user_ids
                FROM directory_groups g
                LEFT JOIN directory_group_members m
                    ON m.org_id = g.org_id AND m.group_id = g.group_id
                WHERE {condition}
                GROUP BY g.org_id, g.group_id
                ORDER BY g.display_name, g.group_id
                OFFSET %s LIMIT %s
                """,
                [*parameters, start_index - 1, count],
            ).fetchall()
        total = int(total_row["total"]) if total_row is not None else 0
        return tuple(_directory_group_from_row(row) for row in rows), total

    def upsert_directory_group(
        self,
        org_id: str,
        *,
        group_id: str,
        display_name: str,
        active: bool,
        member_user_ids: tuple[str, ...] = (),
    ) -> DirectoryGroup:
        with self._connect() as connection:
            set_tenant_context(connection, org_id)
            try:
                row = connection.execute(
                    """
                    INSERT INTO directory_groups (org_id, group_id, display_name, active)
                    VALUES (%s, %s, %s, %s)
                    ON CONFLICT (org_id, group_id) DO UPDATE SET
                        display_name = excluded.display_name,
                        active = excluded.active,
                        version = directory_groups.version + 1,
                        updated_at = now()
                    RETURNING org_id, group_id, display_name, active, version,
                              created_at, updated_at
                    """,
                    (org_id, group_id, display_name, active),
                ).fetchone()
                if row is None:
                    raise LookupError("Directory group was not persisted.")
                connection.execute(
                    """
                    DELETE FROM directory_group_members
                    WHERE org_id = %s AND group_id = %s
                    """,
                    (org_id, group_id),
                )
                if member_user_ids:
                    connection.executemany(
                        """
                        INSERT INTO directory_group_members (org_id, group_id, user_id)
                        VALUES (%s, %s, %s)
                        """,
                        [(org_id, group_id, user_id) for user_id in member_user_ids],
                    )
                row["member_user_ids"] = list(member_user_ids)
            except psycopg.errors.ForeignKeyViolation as exc:
                raise DirectoryConflict(
                    "Directory group contains an unknown user."
                ) from exc
            except psycopg.errors.UniqueViolation as exc:
                raise DirectoryConflict(
                    "Directory group display name is already in use."
                ) from exc
        return _directory_group_from_row(row)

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

    def events_for(
        self,
        principal: Principal,
        *,
        task_id: str | None = None,
        limit: int | None = None,
    ) -> tuple[GovernanceEvent, ...]:
        return self._store.events_for(principal, task_id=task_id, limit=limit)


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
        "evidence": [serialize_evidence(item) for item in report.evidence],
        "plan_provenance": (
            serialize_plan_provenance(report.plan_provenance)
            if report.plan_provenance is not None
            else None
        ),
    }


def _report_from_json(payload: Mapping[str, Any]) -> ReadWorkflowReport:
    critique = payload.get("critique")
    raw_evidence = payload.get("evidence", [])
    raw_provenance = payload.get("plan_provenance")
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
        evidence=tuple(
            deserialize_evidence(item)
            for item in raw_evidence
            if isinstance(item, Mapping)
        ),
        plan_provenance=(
            deserialize_plan_provenance(raw_provenance)
            if isinstance(raw_provenance, Mapping)
            else None
        ),
    )


def _agent_from_row(row: Mapping[str, Any]) -> AgentIdentity:
    return AgentIdentity(
        agent_id=str(row["agent_id"]),
        org_id=str(row["org_id"]),
        owner_user_id=str(row["owner_user_id"]),
        allowed_capabilities=frozenset(row["allowed_capabilities"]),
        active=str(row["status"]) == "active",
    )


class PostgresAgentRegistry:
    """Tenant-scoped agent identity registry for delegated authority."""

    def __init__(self, store: PostgresControlPlaneStore) -> None:
        self._store = store

    def register(self, principal: Principal, agent: AgentIdentity) -> AgentIdentity:
        if agent.org_id != principal.org_id:
            raise PermissionError("Agent identity belongs to another tenant.")
        return self._store.save_agent(principal.org_id, agent)

    def revoke(self, principal: Principal, agent_id: str) -> AgentIdentity:
        return self._store.revoke_agent(principal.org_id, agent_id)

    def get(self, org_id: str, agent_id: str) -> AgentIdentity | None:
        return self._store.get_agent(org_id, agent_id)


def _directory_user_from_row(row: Mapping[str, Any]) -> DirectoryUser:
    return DirectoryUser(
        org_id=row["org_id"],
        user_id=row["user_id"],
        user_name=row["user_name"],
        active=bool(row["active"]),
        version=int(row["version"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _directory_group_from_row(row: Mapping[str, Any]) -> DirectoryGroup:
    members = row.get("member_user_ids") or ()
    return DirectoryGroup(
        org_id=row["org_id"],
        group_id=row["group_id"],
        display_name=row["display_name"],
        active=bool(row["active"]),
        version=int(row["version"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        member_user_ids=tuple(members),
    )
