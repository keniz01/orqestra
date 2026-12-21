"""Client-side starter and worker wiring for governed read workflows."""

from __future__ import annotations

from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor

from execution_kernel import Principal
from read_workflows import ReadPlanStep
from temporalio.client import Client, WorkflowHandle
from temporalio.worker import Worker

from .activities import GovernedActivities
from .contracts import (
    TASK_QUEUE,
    GovernedWorkflowRequest,
    StepRequest,
    temporal_workflow_id,
)
from .workflow import (
    GovernedReadWorkflow,
    OperationalHealthWorkflow,
    ScheduledGovernedReadWorkflow,
)


def create_governed_worker(
    client: Client,
    *,
    activities: GovernedActivities,
    task_queue: str = TASK_QUEUE,
    max_workers: int = 8,
) -> Worker:
    """Build the worker hosting the governed read workflow and its activities.

    Step execution is synchronous (the legacy executor boundary), so activities
    run on a bounded thread pool; deployment wiring owns worker lifecycle.
    """
    if max_workers < 1:
        raise ValueError("max_workers must be positive")
    return Worker(
        client,
        task_queue=task_queue,
        workflows=[
            GovernedReadWorkflow,
            ScheduledGovernedReadWorkflow,
            OperationalHealthWorkflow,
        ],
        activities=[
            activities.execute_step,
            activities.record_terminal_state,
            activities.run_operational_health,
        ],
        activity_executor=ThreadPoolExecutor(
            max_workers=max_workers,
            thread_name_prefix="orqestra-governed",
        ),
    )


async def start_governed_read_workflow(
    client: Client,
    *,
    principal: Principal,
    workflow_id: str,
    steps: Sequence[ReadPlanStep],
    task_queue: str = TASK_QUEUE,
) -> WorkflowHandle:
    """Start a governed read workflow under its deterministic tenant-scoped ID.

    The authenticated principal is the only authority source: the workflow
    input snapshot is built from it, and the Temporal workflow ID derives
    from the same tenant and existing workflow identity.
    """
    request = GovernedWorkflowRequest(
        org_id=principal.org_id,
        user_id=principal.user_id,
        roles=tuple(sorted(principal.roles)),
        workflow_id=workflow_id,
        steps=tuple(
            StepRequest(
                step_id=step.step_id,
                capability=step.capability,
                arguments=dict(step.arguments),
            )
            for step in steps
        ),
    )
    return await client.start_workflow(
        GovernedReadWorkflow.run,
        request,
        id=temporal_workflow_id(principal.org_id, workflow_id),
        task_queue=task_queue,
    )
