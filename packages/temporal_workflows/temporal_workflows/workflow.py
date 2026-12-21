"""Temporal workflow definition owning retries, timeouts, and cancellation."""

from __future__ import annotations

import asyncio

from temporalio import workflow
from temporalio.exceptions import CancelledError

with workflow.unsafe.imports_passed_through():
    from .activities import GovernedActivities
    from .contracts import (
        OPERATIONAL_HEALTH_WORKFLOW_NAME,
        SCHEDULED_WORKFLOW_NAME,
        STEP_RETRY_POLICY,
        STEP_SCHEDULE_TO_CLOSE_TIMEOUT,
        STEP_START_TO_CLOSE_TIMEOUT,
        TERMINAL_RETRY_POLICY,
        TERMINAL_START_TO_CLOSE_TIMEOUT,
        GovernedWorkflowOutcome,
        GovernedWorkflowRequest,
        OperationalHealthOutcome,
        OperationalHealthRequest,
        ScheduledReadRequest,
        StepExecutionRequest,
        StepOutcome,
        TerminalStateRequest,
    )


@workflow.defn(name="GovernedReadWorkflow")
class GovernedReadWorkflow:
    """Execute governed read steps in order under Temporal reliability semantics.

    Retries and timeouts are bounded by the contracts module; the workflow
    input authority snapshot never changes across retries. Cancellation and
    failure record an auditable terminal state before the workflow exits, so
    no run ends without an explicit outcome.
    """

    @workflow.run
    async def run(
        self, request: GovernedWorkflowRequest
    ) -> GovernedWorkflowOutcome:
        outcomes: list[StepOutcome] = []
        status = "completed"
        try:
            for step in request.steps:
                outcome: StepOutcome = await workflow.execute_activity(
                    GovernedActivities.execute_step,  # type: ignore[call-overload, arg-type]  # instance-method activity resolves by defn name at runtime
                    StepExecutionRequest(
                        org_id=request.org_id,
                        user_id=request.user_id,
                        roles=request.roles,
                        workflow_id=request.workflow_id,
                        step=step,
                    ),
                    retry_policy=STEP_RETRY_POLICY,
                    start_to_close_timeout=STEP_START_TO_CLOSE_TIMEOUT,
                    schedule_to_close_timeout=STEP_SCHEDULE_TO_CLOSE_TIMEOUT,
                )
                outcomes.append(outcome)
        except (CancelledError, asyncio.CancelledError):
            # The workflow task itself was cancelled while awaiting a step.
            await self._record_terminal(request, "cancelled", len(outcomes))
            raise
        except Exception as exc:
            # A cancelled activity surfaces as an ActivityError whose cause is
            # the cancellation; classify before recording the terminal state.
            status = "cancelled" if _is_cancellation(exc) else "failed"
            await self._record_terminal(request, status, len(outcomes))
            raise
        await self._record_terminal(request, status, len(outcomes))
        return GovernedWorkflowOutcome(
            workflow_id=request.workflow_id,
            steps=tuple(outcomes),
            terminal_status=status,
        )

    async def _record_terminal(
        self, request: GovernedWorkflowRequest, status: str, steps_completed: int
    ) -> None:
        await workflow.execute_activity(
            GovernedActivities.record_terminal_state,  # type: ignore[arg-type]  # instance-method activity resolves by defn name at runtime
            TerminalStateRequest(
                org_id=request.org_id,
                actor_user_id=request.user_id,
                workflow_id=request.workflow_id,
                status=status,
                steps_completed=steps_completed,
            ),
            retry_policy=TERMINAL_RETRY_POLICY,
            start_to_close_timeout=TERMINAL_START_TO_CLOSE_TIMEOUT,
        )


def _is_cancellation(exc: BaseException) -> bool:
    current: BaseException | None = exc
    for _ in range(8):
        if current is None:
            return False
        if isinstance(current, (CancelledError, asyncio.CancelledError)):
            return True
        current = getattr(current, "cause", None) or current.__cause__
    return False


@workflow.defn(name=SCHEDULED_WORKFLOW_NAME)
class ScheduledGovernedReadWorkflow:
    """Run a saved governed read plan with per-run idempotency identities.

    A Temporal Schedule reuses one input across runs, so the run ID is folded
    into the workflow identity. Step results and terminal audit events from
    one scheduled run can never be replayed as another run's outcome.
    """

    @workflow.run
    async def run(self, request: ScheduledReadRequest) -> GovernedWorkflowOutcome:
        execution_id = f"{request.schedule_id}-{workflow.info().run_id}"
        return await GovernedReadWorkflow().run(
            GovernedWorkflowRequest(
                org_id=request.org_id,
                user_id=request.user_id,
                roles=request.roles,
                workflow_id=execution_id,
                steps=request.steps,
            )
        )


@workflow.defn(name=OPERATIONAL_HEALTH_WORKFLOW_NAME)
class OperationalHealthWorkflow:
    """Run one operational health check for a tenant on a schedule."""

    @workflow.run
    async def run(
        self, request: OperationalHealthRequest
    ) -> OperationalHealthOutcome:
        outcome: OperationalHealthOutcome = await workflow.execute_activity(
            GovernedActivities.run_operational_health,  # type: ignore[call-overload, arg-type]  # instance-method activity resolves by defn name at runtime
            request,
            retry_policy=TERMINAL_RETRY_POLICY,
            start_to_close_timeout=TERMINAL_START_TO_CLOSE_TIMEOUT,
        )
        return outcome
