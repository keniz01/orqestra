"""Idempotent governed-step and terminal-state activities."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from typing import Protocol, TypeVar

from execution_kernel import Principal
from governance import GovernanceEvent, GovernanceEventAppender
from read_workflows import (
    CapabilityResultState,
    GovernedCapabilityResult,
    ReadPlanStep,
    serialize_governed_capability_result,
)
from temporalio import activity
from temporalio.exceptions import ApplicationError

from .contracts import (
    HEALTH_ACTIVITY_NAME,
    STEP_ACTIVITY_NAME,
    TERMINAL_ACTIVITY_NAME,
    IdempotencyConflict,
    OperationalHealthOutcome,
    OperationalHealthRequest,
    StepExecutionRequest,
    StepOutcome,
    TerminalStateRequest,
)

T = TypeVar("T")


class GovernedStepExecutor(Protocol):
    """The existing governed execution boundary, reused during dual-run."""

    def execute(
        self,
        principal: Principal,
        task_id: str,
        step: ReadPlanStep,
    ) -> GovernedCapabilityResult:
        ...


class StepIdempotencyStore(Protocol):
    """Deterministic operation recording used to make activity retries safe."""

    def execute(
        self,
        org_id: str,
        key: str,
        request_hash: str,
        operation: Callable[[], T],
    ) -> T:
        ...


def _step_request_hash(capability: str, arguments: object) -> str:
    canonical = json.dumps(
        {"capability": capability, "arguments": arguments},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _outcome_of(stored: object) -> StepOutcome:
    """Project a stored serialized step result to the workflow-visible outcome.

    The full serialized result is what the idempotency store persists, so the
    caller (in another process) can reconstruct it after the workflow returns
    only this projection across the Temporal boundary.
    """
    if not isinstance(stored, dict):
        raise ApplicationError(
            "stored step result is not a serialized capability result",
            non_retryable=True,
        )
    query_hash = stored.get("query_hash")
    return StepOutcome(
        step_id=str(stored["step_id"]),
        capability=str(stored["capability"]),
        state=str(stored["state"]),
        query_hash=query_hash if isinstance(query_hash, str) else None,
    )


def _denied_result(step: ReadPlanStep) -> GovernedCapabilityResult:
    """Mirror the legacy orchestrator: an authorization denial is a recorded
    DENIED result, not a retryable activity failure."""
    return GovernedCapabilityResult(
        step_id=step.step_id,
        capability=step.capability,
        state=CapabilityResultState.DENIED,
        confidence=None,
    )


class GovernedActivities:
    """Activities for the governed read workflow.

    ``execute_step`` keys every side effect by tenant, workflow, and step, so
    Temporal retries and replays return the recorded outcome instead of
    repeating the external call. The serialized capability result is persisted
    through the idempotency store (worker-side); only the outcome projection
    crosses back to the workflow.
    """

    def __init__(
        self,
        *,
        executor: GovernedStepExecutor,
        idempotency: StepIdempotencyStore,
        audit_sink: GovernanceEventAppender,
        health_check: Callable[
            [OperationalHealthRequest], OperationalHealthOutcome
        ]
        | None = None,
    ) -> None:
        if executor is None:
            raise ValueError("executor is required")
        if idempotency is None:
            raise ValueError("idempotency store is required")
        if audit_sink is None:
            raise ValueError("audit_sink is required")
        self._executor = executor
        self._idempotency = idempotency
        self._audit_sink = audit_sink
        self._health_check = health_check

    @activity.defn(name=HEALTH_ACTIVITY_NAME)
    def run_operational_health(
        self, request: OperationalHealthRequest
    ) -> OperationalHealthOutcome:
        if self._health_check is None:
            raise ApplicationError(
                "operational health check is not configured",
                non_retryable=True,
            )
        return self._health_check(request)

    @activity.defn(name=STEP_ACTIVITY_NAME)
    def execute_step(self, execution: StepExecutionRequest) -> StepOutcome:
        principal = Principal(
            user_id=execution.user_id,
            org_id=execution.org_id,
            roles=frozenset(execution.roles),
        )
        step = ReadPlanStep(
            step_id=execution.step.step_id,
            capability=execution.step.capability,
            arguments=dict(execution.step.arguments),
        )
        key = f"{execution.workflow_id}:{execution.step.step_id}"
        request_hash = _step_request_hash(step.capability, step.arguments)

        def _run() -> dict[str, object]:
            try:
                result = self._executor.execute(
                    principal, execution.workflow_id, step
                )
            except PermissionError:
                result = _denied_result(step)
            return serialize_governed_capability_result(result)

        try:
            stored = self._idempotency.execute(
                execution.org_id,
                key,
                request_hash,
                _run,
            )
        except IdempotencyConflict as exc:
            raise ApplicationError(
                "step idempotency key is bound to a different request",
                non_retryable=True,
            ) from exc
        return _outcome_of(stored)

    @activity.defn(name=TERMINAL_ACTIVITY_NAME)
    def record_terminal_state(self, request: TerminalStateRequest) -> None:
        self._audit_sink.append(
            GovernanceEvent(
                org_id=request.org_id,
                event_type=f"workflow.temporal.{request.status}",
                actor_user_id=request.actor_user_id,
                decision="allow" if request.status == "completed" else "deny",
                reason="Temporal governed read workflow reached a terminal state.",
                capability="workflow.temporal",
                payload={
                    "workflow_id": request.workflow_id,
                    "steps_completed": request.steps_completed,
                    "status": request.status,
                },
            )
        )
