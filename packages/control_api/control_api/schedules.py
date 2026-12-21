"""Tenant-owned workflow schedules and their control-plane service.

A schedule stores a principal-owned saved plan. Temporal Schedules own the
timer and each run gets a run-scoped execution identity, so one run's step
results can never be replayed as another run's outcome. The tenant is always
taken from the authenticated principal; clients never choose it.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import StrEnum
from typing import Any, Protocol
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from execution_kernel import Principal, set_tenant_context
from governance import GovernanceEvent
from read_workflows import ContextAwareReadWorkflowPlanner, ReadPlanStep

from .service import GoalRequest, ReadContextProvider

MAX_CRON_LENGTH = 120
MAX_SCHEDULES_PER_TENANT = 20


class ScheduleKind(StrEnum):
    GOVERNED_READ = "governed_read"
    OPERATIONAL_HEALTH = "operational_health"


class ScheduleConflict(ValueError):
    """Raised when a schedule changed concurrently or already exists."""


class ScheduleNotFound(LookupError):
    """Raised when a schedule does not exist for the tenant."""


@dataclass(frozen=True, slots=True)
class WorkflowSchedule:
    """One durable schedule record owned by a tenant."""

    schedule_id: str
    org_id: str
    owner_user_id: str
    owner_roles: frozenset[str]
    kind: ScheduleKind
    goal: str | None
    steps: tuple[ReadPlanStep, ...]
    cron: str
    time_zone: str
    enabled: bool
    version: int
    created_at: datetime
    updated_at: datetime

    def __post_init__(self) -> None:
        for field_name in ("schedule_id", "org_id", "owner_user_id", "cron"):
            value = getattr(self, field_name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{field_name} must be a non-empty string")
        if len(self.cron) > MAX_CRON_LENGTH:
            raise ValueError("cron exceeds the maximum length")
        if not isinstance(self.kind, ScheduleKind):
            raise ValueError("kind must be a ScheduleKind")
        if len(self.cron.split()) != 5:
            raise ValueError("cron must have five fields")
        if self.kind is ScheduleKind.GOVERNED_READ and not self.steps:
            raise ValueError("governed read schedules require steps")
        if self.kind is ScheduleKind.OPERATIONAL_HEALTH and self.steps:
            raise ValueError("operational health schedules take no steps")
        if self.version < 1:
            raise ValueError("version must be positive")


@dataclass(frozen=True, slots=True)
class ScheduleRequest:
    """User-supplied schedule fields; the server plans and validates the rest."""

    kind: ScheduleKind
    cron: str
    goal: str | None = None
    time_zone: str = "UTC"


class ScheduleRepository(Protocol):
    def create(self, schedule: WorkflowSchedule) -> None:
        ...

    def get(self, org_id: str, schedule_id: str) -> WorkflowSchedule | None:
        ...

    def list(self, org_id: str, *, limit: int = 20) -> tuple[WorkflowSchedule, ...]:
        ...

    def count(self, org_id: str) -> int:
        ...

    def set_enabled(
        self, org_id: str, schedule_id: str, enabled: bool, *, expected_version: int
    ) -> WorkflowSchedule:
        ...

    def delete(self, org_id: str, schedule_id: str) -> None:
        ...


class ScheduleBackend(Protocol):
    """Temporal-side schedule lifecycle for stored records."""

    def create(self, schedule: WorkflowSchedule) -> None:
        ...

    def pause(self, schedule: WorkflowSchedule) -> None:
        ...

    def resume(self, schedule: WorkflowSchedule) -> None:
        ...

    def delete(self, schedule: WorkflowSchedule) -> None:
        ...


class PostgresScheduleRepository:
    """Tenant-scoped schedule persistence with forced-RLS enforcement."""

    def __init__(self, dsn: str) -> None:
        if not dsn.strip():
            raise ValueError("dsn must be a non-empty string")
        self._dsn = dsn

    def _connect(self):
        return psycopg.connect(self._dsn, row_factory=dict_row)

    def create(self, schedule: WorkflowSchedule) -> None:
        try:
            with self._connect() as connection:
                set_tenant_context(connection, schedule.org_id)
                connection.execute(
                    """
                    INSERT INTO workflow_schedules (
                        org_id, schedule_id, owner_user_id, owner_roles, kind,
                        goal, steps_json, cron_expression, time_zone, enabled,
                        version, created_at, updated_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        schedule.org_id,
                        schedule.schedule_id,
                        schedule.owner_user_id,
                        Jsonb(sorted(schedule.owner_roles)),
                        schedule.kind.value,
                        schedule.goal,
                        Jsonb(_steps_json(schedule.steps)) if schedule.steps else None,
                        schedule.cron,
                        schedule.time_zone,
                        schedule.enabled,
                        schedule.version,
                        schedule.created_at,
                        schedule.updated_at,
                    ),
                )
        except psycopg.errors.UniqueViolation as exc:
            raise ScheduleConflict("Schedule already exists.") from exc

    def get(self, org_id: str, schedule_id: str) -> WorkflowSchedule | None:
        with self._connect() as connection:
            set_tenant_context(connection, org_id)
            row = connection.execute(
                "SELECT * FROM workflow_schedules WHERE org_id = %s AND schedule_id = %s",
                (org_id, schedule_id),
            ).fetchone()
        return _schedule_from_row(row) if row is not None else None

    def list(self, org_id: str, *, limit: int = 20) -> tuple[WorkflowSchedule, ...]:
        if not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100")
        with self._connect() as connection:
            set_tenant_context(connection, org_id)
            rows = connection.execute(
                """
                SELECT * FROM workflow_schedules
                WHERE org_id = %s
                ORDER BY created_at DESC, schedule_id
                LIMIT %s
                """,
                (org_id, limit),
            ).fetchall()
        return tuple(_schedule_from_row(row) for row in rows)

    def count(self, org_id: str) -> int:
        with self._connect() as connection:
            set_tenant_context(connection, org_id)
            row = connection.execute(
                "SELECT count(*) AS total FROM workflow_schedules WHERE org_id = %s",
                (org_id,),
            ).fetchone()
        return int(row["total"]) if row is not None else 0

    def set_enabled(
        self, org_id: str, schedule_id: str, enabled: bool, *, expected_version: int
    ) -> WorkflowSchedule:
        with self._connect() as connection:
            set_tenant_context(connection, org_id)
            row = connection.execute(
                """
                UPDATE workflow_schedules
                SET enabled = %s, version = version + 1, updated_at = now()
                WHERE org_id = %s AND schedule_id = %s AND version = %s
                RETURNING *
                """,
                (enabled, org_id, schedule_id, expected_version),
            ).fetchone()
        if row is None:
            raise ScheduleConflict("Schedule changed; reload and retry.")
        return _schedule_from_row(row)

    def delete(self, org_id: str, schedule_id: str) -> None:
        with self._connect() as connection:
            set_tenant_context(connection, org_id)
            deleted = connection.execute(
                "DELETE FROM workflow_schedules WHERE org_id = %s AND schedule_id = %s",
                (org_id, schedule_id),
            ).rowcount
        if not deleted:
            raise ScheduleNotFound("Schedule not found.")


class ScheduleService:
    """Plan, persist, and operate tenant schedules through a Temporal backend."""

    def __init__(
        self,
        repository: ScheduleRepository,
        backend: ScheduleBackend,
        *,
        planner: ContextAwareReadWorkflowPlanner,
        context: ReadContextProvider,
        audit_sink: Callable[[GovernanceEvent], None] | None = None,
        approval_required: frozenset[str] = frozenset(),
        allowed_roles: frozenset[str] = frozenset({"admin"}),
        max_per_tenant: int = MAX_SCHEDULES_PER_TENANT,
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ) -> None:
        if max_per_tenant < 1:
            raise ValueError("max_per_tenant must be positive")
        if not allowed_roles:
            raise ValueError("allowed_roles must not be empty")
        self._repository = repository
        self._backend = backend
        self._planner = planner
        self._context = context
        self._audit_sink = audit_sink
        self._approval_required = frozenset(approval_required)
        self._allowed_roles = frozenset(
            role.strip().lower() for role in allowed_roles
        )
        self._max_per_tenant = max_per_tenant
        self._clock = clock

    def create(
        self, principal: Principal, request: ScheduleRequest
    ) -> WorkflowSchedule:
        self._require_role(principal)
        if self._repository.count(principal.org_id) >= self._max_per_tenant:
            raise ValueError("Schedule quota exceeded for this tenant.")
        if not isinstance(request, ScheduleRequest):
            raise TypeError("request must be a ScheduleRequest")
        if not isinstance(request.kind, ScheduleKind):
            raise ValueError("kind must be a ScheduleKind")
        cron = request.cron.strip() if isinstance(request.cron, str) else ""
        if not cron or len(cron) > MAX_CRON_LENGTH or len(cron.split()) != 5:
            raise ValueError("cron must be a five-field expression.")
        time_zone = (
            request.time_zone.strip() if isinstance(request.time_zone, str) else ""
        ) or "UTC"
        goal: str | None = None
        steps: tuple[ReadPlanStep, ...] = ()
        if request.kind is ScheduleKind.GOVERNED_READ:
            goal = GoalRequest(request.goal or "").goal
            context = self._context.build(principal, goal)
            plan = self._planner.plan_for(principal, goal, context)
            if any(
                step.capability in self._approval_required
                for step in plan.steps
            ):
                raise PermissionError(
                    "Scheduled workflows cannot require interactive approval."
                )
            steps = plan.steps
        now = self._clock()
        schedule = WorkflowSchedule(
            schedule_id=uuid4().hex,
            org_id=principal.org_id,
            owner_user_id=principal.user_id,
            owner_roles=principal.roles,
            kind=request.kind,
            goal=goal,
            steps=steps,
            cron=cron,
            time_zone=time_zone,
            enabled=True,
            version=1,
            created_at=now,
            updated_at=now,
        )
        self._repository.create(schedule)
        try:
            self._backend.create(schedule)
        except Exception:
            self._repository.delete(principal.org_id, schedule.schedule_id)
            raise
        self._audit(principal, "schedule.created", schedule)
        return schedule

    def list(
        self, principal: Principal, *, limit: int = 20
    ) -> tuple[WorkflowSchedule, ...]:
        return self._repository.list(principal.org_id, limit=limit)

    def set_enabled(
        self,
        principal: Principal,
        schedule_id: str,
        enabled: bool,
        *,
        expected_version: int,
    ) -> WorkflowSchedule:
        schedule = self._owned(principal, schedule_id)
        if schedule.enabled is enabled:
            return schedule
        if enabled:
            updated = self._repository.set_enabled(
                principal.org_id,
                schedule_id,
                True,
                expected_version=expected_version,
            )
            try:
                self._backend.resume(schedule)
            except Exception:
                self._repository.set_enabled(
                    principal.org_id,
                    schedule_id,
                    False,
                    expected_version=updated.version,
                )
                raise
        else:
            self._backend.pause(schedule)
            try:
                updated = self._repository.set_enabled(
                    principal.org_id,
                    schedule_id,
                    False,
                    expected_version=expected_version,
                )
            except Exception:
                self._backend.resume(schedule)
                raise
        self._audit(
            principal,
            "schedule.resumed" if enabled else "schedule.paused",
            updated,
        )
        return updated

    def delete(self, principal: Principal, schedule_id: str) -> None:
        schedule = self._owned(principal, schedule_id)
        self._backend.delete(schedule)
        self._repository.delete(principal.org_id, schedule_id)
        self._audit(principal, "schedule.deleted", schedule)

    def _owned(
        self, principal: Principal, schedule_id: str
    ) -> WorkflowSchedule:
        schedule = self._repository.get(principal.org_id, schedule_id)
        if schedule is None:
            raise ScheduleNotFound("Schedule not found.")
        if (
            principal.user_id != schedule.owner_user_id
            and not principal.roles & self._allowed_roles
        ):
            raise PermissionError("Schedule is not available to this principal.")
        return schedule

    def _require_role(self, principal: Principal) -> None:
        if not principal.roles & self._allowed_roles:
            raise PermissionError("Schedule operation requires an allowed role.")

    def _audit(
        self,
        principal: Principal,
        event_type: str,
        schedule: WorkflowSchedule,
    ) -> None:
        if self._audit_sink is None:
            return
        self._audit_sink(
            GovernanceEvent(
                org_id=principal.org_id,
                event_type=event_type,
                actor_user_id=principal.user_id,
                decision="allow",
                reason="Workflow schedule lifecycle change.",
                capability="workflow.schedule",
                payload={
                    "schedule_id": schedule.schedule_id,
                    "kind": schedule.kind.value,
                    "cron": schedule.cron,
                    "enabled": schedule.enabled,
                    "version": schedule.version,
                },
            )
        )


def _steps_json(steps: tuple[ReadPlanStep, ...]) -> list[dict[str, object]]:
    return [
        {
            "step_id": step.step_id,
            "capability": step.capability,
            "arguments": dict(step.arguments),
        }
        for step in steps
    ]


def _steps_from_json(value: object) -> tuple[ReadPlanStep, ...]:
    if value is None:
        return ()
    if not isinstance(value, list):
        raise ValueError("steps_json must be a list")
    steps: list[ReadPlanStep] = []
    for item in value:
        if not isinstance(item, Mapping):
            raise ValueError("steps_json entries must be objects")
        steps.append(
            ReadPlanStep(
                item["step_id"],  # type: ignore[arg-type]
                item["capability"],  # type: ignore[arg-type]
                item.get("arguments", {}),  # type: ignore[arg-type]
            )
        )
    return tuple(steps)


def _schedule_from_row(row: Mapping[str, Any]) -> WorkflowSchedule:
    roles = row["owner_roles"]
    if not isinstance(roles, list):
        raise ValueError("owner_roles must be a list")
    return WorkflowSchedule(
        schedule_id=row["schedule_id"],
        org_id=row["org_id"],
        owner_user_id=row["owner_user_id"],
        owner_roles=frozenset(str(role) for role in roles),
        kind=ScheduleKind(row["kind"]),
        goal=row["goal"],
        steps=_steps_from_json(row["steps_json"]),
        cron=row["cron_expression"],
        time_zone=row["time_zone"],
        enabled=bool(row["enabled"]),
        version=int(row["version"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )
