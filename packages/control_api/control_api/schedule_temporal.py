"""Temporal Schedule lifecycle for stored workflow schedules."""

from __future__ import annotations

from datetime import timedelta

from temporal_workflows import (
    TASK_QUEUE,
    OperationalHealthRequest,
    OperationalHealthWorkflow,
    ScheduledGovernedReadWorkflow,
    ScheduledReadRequest,
    StepRequest,
    temporal_workflow_id,
)
from temporalio.client import ScheduleActionStartWorkflow, ScheduleOverlapPolicy

from .schedules import ScheduleKind, WorkflowSchedule
from .temporal_runtime import TemporalRuntime


class TemporalScheduleBackend:
    """Create and operate Temporal Schedules for tenant schedule records."""

    def __init__(
        self, runtime: TemporalRuntime, *, task_queue: str = TASK_QUEUE
    ) -> None:
        self._runtime = runtime
        self._task_queue = task_queue

    def create(self, schedule: WorkflowSchedule) -> None:
        self._runtime.create_schedule(
            _schedule_id(schedule),
            _action(schedule, task_queue=self._task_queue),
            cron=schedule.cron,
            time_zone=schedule.time_zone,
            overlap=ScheduleOverlapPolicy.SKIP,
            catchup_window=timedelta(minutes=5),
        )

    def pause(self, schedule: WorkflowSchedule) -> None:
        self._runtime.pause_schedule(_schedule_id(schedule))

    def resume(self, schedule: WorkflowSchedule) -> None:
        self._runtime.resume_schedule(_schedule_id(schedule))

    def delete(self, schedule: WorkflowSchedule) -> None:
        self._runtime.delete_schedule(_schedule_id(schedule))


def _schedule_id(schedule: WorkflowSchedule) -> str:
    return temporal_workflow_id(
        schedule.org_id, f"schedule-{schedule.schedule_id}"
    )


def _action(
    schedule: WorkflowSchedule, *, task_queue: str
) -> ScheduleActionStartWorkflow:
    if schedule.kind is ScheduleKind.GOVERNED_READ:
        return ScheduleActionStartWorkflow(
            ScheduledGovernedReadWorkflow.run,
            ScheduledReadRequest(
                org_id=schedule.org_id,
                user_id=schedule.owner_user_id,
                roles=tuple(sorted(schedule.owner_roles)),
                schedule_id=schedule.schedule_id,
                steps=tuple(
                    StepRequest(
                        step_id=step.step_id,
                        capability=step.capability,
                        arguments=dict(step.arguments),
                    )
                    for step in schedule.steps
                ),
            ),
            id=_schedule_id(schedule),
            task_queue=task_queue,
        )
    if schedule.kind is ScheduleKind.OPERATIONAL_HEALTH:
        return ScheduleActionStartWorkflow(
            OperationalHealthWorkflow.run,
            OperationalHealthRequest(
                org_id=schedule.org_id,
                user_id=schedule.owner_user_id,
                schedule_id=schedule.schedule_id,
            ),
            id=_schedule_id(schedule),
            task_queue=task_queue,
        )
    raise ValueError("unsupported schedule kind")


__all__ = ["TemporalScheduleBackend"]
