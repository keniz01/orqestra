from __future__ import annotations

from datetime import datetime, timezone

import pytest

from control_api.schedule_temporal import TemporalScheduleBackend
from control_api.schedules import (
    ScheduleConflict,
    ScheduleKind,
    ScheduleNotFound,
    ScheduleRequest,
    ScheduleService,
    WorkflowSchedule,
)
from execution_kernel import Principal
from read_workflows import GovernedContext, ReadPlanStep, ReadWorkflowPlan

NOW = datetime(2026, 12, 21, tzinfo=timezone.utc)


class _Repository:
    def __init__(self) -> None:
        self.records: dict[tuple[str, str], WorkflowSchedule] = {}

    def create(self, schedule):
        key = (schedule.org_id, schedule.schedule_id)
        if key in self.records:
            raise ScheduleConflict("Schedule already exists.")
        self.records[key] = schedule

    def get(self, org_id, schedule_id):
        return self.records.get((org_id, schedule_id))

    def list(self, org_id, *, limit=20):
        values = sorted(
            (item for (owner, _), item in self.records.items() if owner == org_id),
            key=lambda item: (item.created_at, item.schedule_id),
            reverse=True,
        )
        return tuple(values[:limit])

    def count(self, org_id):
        return sum(1 for owner, _ in self.records if owner == org_id)

    def set_enabled(self, org_id, schedule_id, enabled, *, expected_version):
        current = self.records.get((org_id, schedule_id))
        if current is None or current.version != expected_version:
            raise ScheduleConflict("Schedule changed; reload and retry.")
        updated = WorkflowSchedule(
            schedule_id=current.schedule_id,
            org_id=current.org_id,
            owner_user_id=current.owner_user_id,
            owner_roles=current.owner_roles,
            kind=current.kind,
            goal=current.goal,
            steps=current.steps,
            cron=current.cron,
            time_zone=current.time_zone,
            enabled=enabled,
            version=current.version + 1,
            created_at=current.created_at,
            updated_at=NOW,
        )
        self.records[(org_id, schedule_id)] = updated
        return updated

    def delete(self, org_id, schedule_id):
        if self.records.pop((org_id, schedule_id), None) is None:
            raise ScheduleNotFound("Schedule not found.")


class _Backend:
    def __init__(self, *, fail_create=False, fail_pause=False):
        self.calls = []
        self.fail_create = fail_create
        self.fail_pause = fail_pause

    def create(self, schedule):
        self.calls.append(("create", schedule.schedule_id))
        if self.fail_create:
            raise RuntimeError("temporal unavailable")

    def pause(self, schedule):
        self.calls.append(("pause", schedule.schedule_id))
        if self.fail_pause:
            raise RuntimeError("temporal unavailable")

    def resume(self, schedule):
        self.calls.append(("resume", schedule.schedule_id))

    def delete(self, schedule):
        self.calls.append(("delete", schedule.schedule_id))


class _Planner:
    def plan_for(self, principal, goal, context, *, budget=None):
        return ReadWorkflowPlan(
            goal=goal,
            steps=(
                ReadPlanStep(
                    "read", "data.plan_read_query", {"goal": goal}
                ),
            ),
        )


class _Context:
    def build(self, principal, goal):
        return GovernedContext(tenant_id=principal.org_id)


def _principal(roles=frozenset({"admin"})):
    return Principal(user_id="user-1", org_id="org-1", roles=roles)


def _service(*, backend=None, repository=None, allowed_roles=frozenset({"admin"}), max_per_tenant=20, approval_required=frozenset()):
    events = []
    service = ScheduleService(
        repository or _Repository(),
        backend or _Backend(),
        planner=_Planner(),
        context=_Context(),
        audit_sink=events.append,
        allowed_roles=allowed_roles,
        max_per_tenant=max_per_tenant,
        approval_required=approval_required,
        clock=lambda: NOW,
    )
    return service, events


def _read_request(cron="*/5 * * * *", goal="monthly revenue"):
    return ScheduleRequest(
        kind=ScheduleKind.GOVERNED_READ, cron=cron, goal=goal
    )


def test_create_plans_persists_backs_and_audits():
    service, events = _service()

    schedule = service.create(_principal(), _read_request())

    assert schedule.org_id == "org-1"
    assert schedule.owner_user_id == "user-1"
    assert schedule.kind is ScheduleKind.GOVERNED_READ
    assert [step.step_id for step in schedule.steps] == ["read"]
    assert service.list(_principal())[0] == schedule
    assert [event.event_type for event in events] == ["schedule.created"]


def test_create_requires_an_allowed_role():
    service, events = _service()

    with pytest.raises(PermissionError, match="role"):
        service.create(_principal(frozenset({"viewer"})), _read_request())

    assert events == []


def test_create_enforces_the_tenant_quota():
    service, _ = _service(max_per_tenant=1)
    service.create(_principal(), _read_request())

    with pytest.raises(ValueError, match="quota"):
        service.create(_principal(), _read_request())


def test_create_rejects_plans_that_need_approval():
    service, _ = _service(
        approval_required=frozenset({"data.plan_read_query"})
    )

    with pytest.raises(PermissionError, match="approval"):
        service.create(_principal(), _read_request())


def test_create_compensates_when_the_backend_fails():
    repository = _Repository()
    service, _ = _service(repository=repository, backend=_Backend(fail_create=True))

    with pytest.raises(RuntimeError):
        service.create(_principal(), _read_request())

    assert repository.records == {}


def test_pause_and_resume_keep_the_backend_and_record_in_step():
    backend = _Backend()
    service, events = _service(backend=backend)
    schedule = service.create(_principal(), _read_request())

    paused = service.set_enabled(
        _principal(), schedule.schedule_id, False, expected_version=1
    )
    resumed = service.set_enabled(
        _principal(), schedule.schedule_id, True, expected_version=2
    )

    assert paused.enabled is False
    assert resumed.enabled is True
    assert backend.calls[1:] == [
        ("pause", schedule.schedule_id),
        ("resume", schedule.schedule_id),
    ]
    assert [event.event_type for event in events][-2:] == [
        "schedule.paused",
        "schedule.resumed",
    ]


def test_pause_failure_leaves_the_record_enabled():
    service, _ = _service(backend=_Backend(fail_pause=True))
    schedule = service.create(_principal(), _read_request())

    with pytest.raises(RuntimeError):
        service.set_enabled(
            _principal(), schedule.schedule_id, False, expected_version=1
        )

    assert service.list(_principal())[0].enabled is True


def test_delete_removes_the_temporal_schedule_before_the_record():
    backend = _Backend()
    service, events = _service(backend=backend)
    schedule = service.create(_principal(), _read_request())

    service.delete(_principal(), schedule.schedule_id)

    assert backend.calls[-1] == ("delete", schedule.schedule_id)
    assert service.list(_principal()) == ()
    assert events[-1].event_type == "schedule.deleted"


def test_non_owner_without_an_allowed_role_cannot_operate_a_schedule():
    service, _ = _service(allowed_roles=frozenset({"admin"}))
    schedule = service.create(_principal(), _read_request())
    other = Principal(
        user_id="user-2", org_id="org-1", roles=frozenset({"viewer"})
    )

    with pytest.raises(PermissionError):
        service.set_enabled(
            other, schedule.schedule_id, False, expected_version=1
        )
    with pytest.raises(PermissionError):
        service.delete(other, schedule.schedule_id)


def test_schedule_record_validates_cron_and_kind_payloads():
    with pytest.raises(ValueError, match="five fields"):
        WorkflowSchedule(
            schedule_id="a",
            org_id="org-1",
            owner_user_id="user-1",
            owner_roles=frozenset(),
            kind=ScheduleKind.GOVERNED_READ,
            goal="goal",
            steps=(ReadPlanStep("read", "data.plan_read_query"),),
            cron="* * * *",
            time_zone="UTC",
            enabled=True,
            version=1,
            created_at=NOW,
            updated_at=NOW,
        )
    with pytest.raises(ValueError, match="steps"):
        WorkflowSchedule(
            schedule_id="a",
            org_id="org-1",
            owner_user_id="user-1",
            owner_roles=frozenset(),
            kind=ScheduleKind.GOVERNED_READ,
            goal="goal",
            steps=(),
            cron="* * * * *",
            time_zone="UTC",
            enabled=True,
            version=1,
            created_at=NOW,
            updated_at=NOW,
        )


class _Runtime:
    def __init__(self):
        self.calls = []

    def create_schedule(self, schedule_id, action, **kwargs):
        self.calls.append(("create", schedule_id, action, kwargs))

    def pause_schedule(self, schedule_id):
        self.calls.append(("pause", schedule_id))

    def resume_schedule(self, schedule_id):
        self.calls.append(("resume", schedule_id))

    def delete_schedule(self, schedule_id):
        self.calls.append(("delete", schedule_id))


def _schedule(kind=ScheduleKind.GOVERNED_READ):
    return WorkflowSchedule(
        schedule_id="abc123",
        org_id="org-1",
        owner_user_id="user-1",
        owner_roles=frozenset({"admin"}),
        kind=kind,
        goal="monthly revenue" if kind is ScheduleKind.GOVERNED_READ else None,
        steps=(
            (ReadPlanStep("read", "data.plan_read_query", {"goal": "revenue"}),)
            if kind is ScheduleKind.GOVERNED_READ
            else ()
        ),
        cron="*/5 * * * *",
        time_zone="UTC",
        enabled=True,
        version=1,
        created_at=NOW,
        updated_at=NOW,
    )


def test_temporal_backend_maps_schedule_records_to_actions():
    runtime = _Runtime()
    backend = TemporalScheduleBackend(runtime)

    backend.create(_schedule())
    backend.create(_schedule(ScheduleKind.OPERATIONAL_HEALTH))
    backend.pause(_schedule())
    backend.resume(_schedule())
    backend.delete(_schedule())

    created = [call for call in runtime.calls if call[0] == "create"]
    assert created[0][1] == "orqestra:org-1:schedule-abc123"
    assert created[0][2].workflow == "ScheduledGovernedReadWorkflow"
    assert created[0][2].id == "orqestra:org-1:schedule-abc123"
    assert created[0][2].args[0].schedule_id == "abc123"
    assert created[1][2].workflow == "OperationalHealthWorkflow"
    assert created[1][2].args[0].org_id == "org-1"
    assert [call[0] for call in runtime.calls] == [
        "create",
        "create",
        "pause",
        "resume",
        "delete",
    ]
