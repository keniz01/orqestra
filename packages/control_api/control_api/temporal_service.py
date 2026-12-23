"""Backend-selecting governed read service for shadow/temporal modes.

``shadow`` runs the Temporal workflow and a direct step-by-step execution for
comparison, records divergence as a metric plus a governance event, and
returns the directly assembled result (that path stays authoritative).
``temporal`` returns the Temporal-assembled result. Only ``shadow`` and
``temporal`` are accepted backends; the custom workflow engine was deleted
in Wave 3-E, so there is no ``legacy`` backend.

Step execution is read-only and idempotency-keyed in both paths, so dual-run
re-executes reads but never repeats a side effect under a retry.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import replace
from typing import Protocol

from execution_kernel import Principal
from governance import GovernanceEvent, GovernanceLedger
from governed_orchestrator import (
    GovernedCapabilityExecutor,
    GovernedReadOutcome,
)
from governed_orchestrator.report_store import WorkflowReportStore
from read_workflows import (
    CapabilityResultState,
    ContextAwareReadWorkflowPlanner,
    CritiqueState,
    GovernedCapabilityResult,
    GovernedContext,
    ResultAssemblingReadWorkflowRunner,
    ReadPlanStep,
    ReadWorkflowPlan,
    ReadWorkflowReport,
    ReadWorkflowReplanner,
    ReadWorkflowResult,
    ReadWorkflowCritic,
    WorkflowCritique,
    WorkflowResultState,
    deserialize_governed_capability_result,
)
from task_runtime import PlanStep, Task, TaskNotFound, TaskRepository, TaskStatus
from temporal_workflows import (
    GovernedWorkflowOutcome,
    IdempotencyRecord,
    shadow_verify,
)

from .approvals import ApprovalCoordinator
from .service import TimelineStep, WorkflowTimeline
from .temporal_runtime import TemporalRuntime

ShadowRecorder = Callable[[bool, tuple[str, ...]], None]


class WorkflowReplanLimitError(PermissionError):
    """Raised when a replacement plan broadens authority or budgets."""


class _StepResultReader(Protocol):
    """Protocol: read one persisted serialized step result by idempotency key."""

    def get(self, org_id: str, key: str) -> IdempotencyRecord | None:
        ...


class WorkflowBackendService:
    """Plan once, then execute via Temporal (authoritative or shadow)."""

    def __init__(
        self,
        *,
        backend: str,
        planner: ContextAwareReadWorkflowPlanner,
        runtime: TemporalRuntime,
        tasks: TaskRepository,
        reports: WorkflowReportStore,
        step_results: _StepResultReader,
        ledger: GovernanceLedger,
        executor: GovernedCapabilityExecutor,
        runner: ResultAssemblingReadWorkflowRunner | None = None,
        critic: ReadWorkflowCritic | None = None,
        shadow_recorder: ShadowRecorder | None = None,
        replanner: ReadWorkflowReplanner | None = None,
        max_replans: int = 1,
        approvals: ApprovalCoordinator | None = None,
        approval_required: frozenset[str] = frozenset(),
        approval_ttl_seconds: int = 3_600,
        outcome_recorder: Callable[[str], None] | None = None,
    ) -> None:
        if backend not in {"shadow", "temporal"}:
            raise ValueError("WorkflowBackendService requires shadow or temporal")
        if max_replans < 0:
            raise ValueError("max_replans must not be negative")
        if approval_ttl_seconds < 1:
            raise ValueError("approval_ttl_seconds must be positive")
        normalized_approval_required = frozenset(
            capability.strip()
            for capability in approval_required
            if isinstance(capability, str) and capability.strip()
        )
        if len(normalized_approval_required) != len(approval_required):
            raise ValueError("approval_required must contain non-empty capabilities")
        self._approvals = approvals
        self._approval_required = normalized_approval_required
        self._approval_ttl_seconds = approval_ttl_seconds
        self._replanner = replanner
        self._max_replans = max_replans
        self._backend = backend
        self._planner = planner
        self._runtime = runtime
        self._tasks = tasks
        self._reports = reports
        self._step_results = step_results
        self._ledger = ledger
        self._executor = executor
        self._runner = runner or ResultAssemblingReadWorkflowRunner()
        self._critic = critic
        self._shadow_recorder = shadow_recorder
        self._outcome_recorder = outcome_recorder

    # -- goal entry point (same shape GovernedReadControl expects) ----------

    def run_goal(
        self, principal: Principal, goal: str, context: GovernedContext
    ) -> GovernedReadOutcome:
        plan = self._planner.plan_for(principal, goal, context)
        required = self._required_approval(plan.steps)
        if required is not None:
            return self._await_approval(principal, plan, required)
        return self.run_plan(principal, plan)

    def resume(
        self, principal: Principal, trace_id: str
    ) -> GovernedReadOutcome:
        """Resume a workflow parked in ``waiting_approval`` after a decision."""

        task = self._tasks.get(principal, trace_id)
        if task.status is not TaskStatus.WAITING_APPROVAL:
            raise ValueError("Workflow is not waiting for approval.")
        required = self._required_approval(task.steps)
        if required is None or not self._require_approvals().is_approved(
            principal, task_id=task.task_id, capability=required
        ):
            raise PermissionError("Approval is not active for this workflow.")
        task = self._tasks.transition(
            principal,
            task.task_id,
            TaskStatus.RUNNING,
            expected_version=task.version,
        )
        self._emit(
            principal,
            task.task_id,
            "workflow.resumed",
            "allow",
            "Governed read workflow resumed after approval.",
            payload={"backend": self._backend, "capability": required},
        )
        plan = ReadWorkflowPlan(
            goal=task.goal,
            steps=tuple(
                ReadPlanStep(step.step_id, step.capability, step.input)
                for step in task.steps
            ),
        )
        return self._run_backend(principal, task, plan)

    def run_plan(
        self, principal: Principal, plan: ReadWorkflowPlan
    ) -> GovernedReadOutcome:
        # Bounded replanning, mirroring the deleted GovernedReadWorkflowService:
        # a replacement plan may narrow, never broaden, capabilities or budgets.
        original_capabilities = {step.capability for step in plan.steps}
        original_budget = plan.budget
        for attempt in range(self._max_replans + 1):
            outcome = self._run_once(principal, plan)
            critique = outcome.result.critique
            if (
                critique is None
                or critique.state is not CritiqueState.NEEDS_REVIEW
                or outcome.result.state is not WorkflowResultState.PARTIAL
                or self._replanner is None
                or attempt >= self._max_replans
            ):
                return outcome
            replacement = self._replanner.replan(
                plan.goal, plan, outcome.result, attempt + 1
            )
            if replacement.budget.max_steps > original_budget.max_steps:
                raise WorkflowReplanLimitError(
                    "Replanning cannot increase the workflow step budget."
                )
            if replacement.budget.max_evidence > original_budget.max_evidence:
                raise WorkflowReplanLimitError(
                    "Replanning cannot increase the workflow evidence budget."
                )
            if not {
                step.capability for step in replacement.steps
            }.issubset(original_capabilities):
                raise WorkflowReplanLimitError(
                    "Replanning cannot broaden workflow capabilities."
                )
            plan = replacement
        raise AssertionError("bounded replanning loop exhausted unexpectedly")

    def _run_once(
        self, principal: Principal, plan: ReadWorkflowPlan
    ) -> GovernedReadOutcome:
        task = self._create_running_task(principal, plan)
        return self._run_backend(principal, task, plan)

    def _create_running_task(
        self, principal: Principal, plan: ReadWorkflowPlan
    ) -> Task:
        task = self._tasks.create(
            principal,
            plan.goal,
            (
                PlanStep(step.step_id, step.capability, step.arguments)
                for step in plan.steps
            ),
        )
        task = self._tasks.transition(
            principal,
            task.task_id,
            TaskStatus.RUNNING,
            expected_version=task.version,
        )
        self._emit(
            principal,
            task.task_id,
            "workflow.started",
            "allow",
            "Governed read workflow started.",
            payload={"backend": self._backend, "plan_steps": len(plan.steps)},
        )
        return task

    def _run_backend(
        self, principal: Principal, task: Task, plan: ReadWorkflowPlan
    ) -> GovernedReadOutcome:
        if self._backend == "shadow":
            return self._run_shadow(principal, task, plan)
        return self._run_temporal(principal, task, plan)

    def _required_approval(self, steps) -> str | None:
        for step in steps:
            if step.capability in self._approval_required:
                return step.capability
        return None

    def _require_approvals(self) -> ApprovalCoordinator:
        if self._approvals is None:
            raise PermissionError("Approval plane is not configured.")
        return self._approvals

    def _await_approval(
        self,
        principal: Principal,
        plan: ReadWorkflowPlan,
        capability: str,
    ) -> GovernedReadOutcome:
        """Park a workflow until a just-in-time approval request is decided."""

        task = self._create_running_task(principal, plan)
        approval = self._require_approvals().ensure_pending(
            principal,
            task_id=task.task_id,
            capability=capability,
            reason=f"Approval required for {capability}.",
            ttl_seconds=self._approval_ttl_seconds,
        )
        task = self._tasks.transition(
            principal,
            task.task_id,
            TaskStatus.WAITING_APPROVAL,
            expected_version=task.version,
        )
        result = replace(
            ReadWorkflowResult(
                state=WorkflowResultState.BLOCKED,
                reason=f"Approval required for {capability}.",
                values={"approval_id": approval.approval_id},
            ),
            trace_id=task.task_id,
        )
        report = ReadWorkflowReport.from_result(
            plan.goal,
            result,
            trace_id=task.task_id,
            plan_provenance=plan.provenance,
        )
        self._reports.save(principal.org_id, report)
        self._emit(
            principal,
            task.task_id,
            "workflow.awaiting_approval",
            "allow",
            "Governed read workflow is waiting for approval.",
            payload={
                "approval_id": approval.approval_id,
                "capability": capability,
                "backend": self._backend,
            },
        )
        return GovernedReadOutcome(task, result, report=report)

    def report_for(
        self, principal: Principal, trace_id: str
    ) -> ReadWorkflowReport | None:
        return self._reports.get(principal.org_id, trace_id)

    def reports_for(
        self, principal: Principal, *, limit: int = 20
    ) -> tuple[ReadWorkflowReport, ...]:
        return self._reports.list(principal.org_id, limit=limit)

    def timeline_for(
        self, principal: Principal, trace_id: str
    ) -> WorkflowTimeline | None:
        try:
            task = self._tasks.get(principal, trace_id)
        except TaskNotFound:
            return None
        report = self._reports.get(principal.org_id, trace_id)
        steps = []
        for step in task.steps:
            record = self._step_results.get(
                principal.org_id, f"{task.task_id}:{step.step_id}"
            )
            steps.append(
                TimelineStep(
                    step_id=step.step_id,
                    capability=step.capability,
                    status="completed" if record is not None else step.status.value,
                    observed_at=(
                        record.created_at.isoformat() if record is not None else None
                    ),
                )
            )
        return WorkflowTimeline(
            trace_id=task.task_id,
            task_status=task.status.value,
            version=task.version,
            steps=tuple(steps),
            updated_at=task.updated_at.isoformat(),
            report_state=report.state.value if report is not None else None,
        )

    def cancel(self, principal: Principal, trace_id: str) -> None:
        task = self._tasks.get(principal, trace_id)
        self._runtime.cancel(principal.org_id, trace_id)
        if task.status is TaskStatus.RUNNING:
            self._tasks.transition(
                principal,
                trace_id,
                TaskStatus.CANCELLED,
                expected_version=task.version,
            )

    # -- backends ------------------------------------------------------------

    def _run_temporal(
        self, principal: Principal, task: Task, plan: ReadWorkflowPlan
    ) -> GovernedReadOutcome:
        try:
            outcome = self._runtime.run_workflow(
                principal, task.task_id, plan.steps
            )
            results = self._temporal_results(principal, task, plan, outcome)
        except Exception as exc:
            return self._finish_failure(principal, task, plan, exc)
        return self._finish(principal, task, plan, results)

    def _run_shadow(
        self, principal: Principal, task: Task, plan: ReadWorkflowPlan
    ) -> GovernedReadOutcome:
        temporal_outcome: GovernedWorkflowOutcome | None = None
        temporal_error: str | None = None
        try:
            temporal_outcome = self._runtime.run_workflow(
                principal, task.task_id, plan.steps
            )
        except Exception as exc:
            temporal_error = type(exc).__name__
            temporal_outcome = None
        legacy_results = [
            self._execute_legacy_step(principal, task.task_id, step)
            for step in plan.steps
        ]
        if temporal_outcome is None:
            self._record_shadow(
                principal,
                task.task_id,
                matched=False,
                differences=(
                    "temporal unavailable or failed"
                    if temporal_error is None
                    else f"temporal unavailable or failed ({temporal_error})",
                ),
            )
        else:
            report = shadow_verify(
                workflow_id=task.task_id,
                legacy_steps=tuple(
                    (item.step_id, item.state.value) for item in legacy_results
                ),
                temporal=temporal_outcome,
            )
            self._record_shadow(
                principal,
                task.task_id,
                matched=report.matched,
                differences=report.differences,
            )
        return self._finish(principal, task, plan, legacy_results)

    # -- step execution ------------------------------------------------------

    def _execute_legacy_step(
        self, principal: Principal, task_id: str, step: ReadPlanStep
    ) -> GovernedCapabilityResult:
        self._emit(
            principal,
            task_id,
            "capability.invocation_started",
            "allow",
            "Invoking injected governed capability.",
            capability=step.capability,
            payload={"step_id": step.step_id},
        )
        try:
            result = self._executor.execute(principal, task_id, step)
        except PermissionError as exc:
            result = GovernedCapabilityResult(
                step_id=step.step_id,
                capability=step.capability,
                state=CapabilityResultState.DENIED,
                confidence=None,
            )
            self._emit(
                principal,
                task_id,
                "capability.invocation_denied",
                "deny",
                str(exc) or "Governed capability denied.",
                capability=step.capability,
                payload={"step_id": step.step_id},
            )
            return result
        except Exception as exc:
            result = GovernedCapabilityResult(
                step_id=step.step_id,
                capability=step.capability,
                state=CapabilityResultState.FAILED,
            )
            self._emit(
                principal,
                task_id,
                "capability.invocation_failed",
                "deny",
                str(exc) or "Governed capability failed.",
                capability=step.capability,
                payload={"step_id": step.step_id},
            )
            return result
        if result.step_id != step.step_id or result.capability != step.capability:
            raise ValueError("Executor result does not match the planned step.")
        return result

    def _temporal_results(
        self,
        principal: Principal,
        task: Task,
        plan: ReadWorkflowPlan,
        outcome: GovernedWorkflowOutcome,
    ) -> list[GovernedCapabilityResult]:
        results: list[GovernedCapabilityResult] = []
        for step in plan.steps:
            record = self._step_results.get(
                principal.org_id, f"{task.task_id}:{step.step_id}"
            )
            if record is None or not isinstance(record.response, Mapping):
                raise RuntimeError(
                    "Temporal step result was not persisted for every step."
                )
            result = deserialize_governed_capability_result(record.response)
            if result.step_id != step.step_id or result.capability != step.capability:
                raise RuntimeError("Persisted step result does not match plan.")
            results.append(result)
        return results

    # -- shared finish path (mirrors the legacy orchestrator's outcome) -----

    def _finish(
        self,
        principal: Principal,
        task: Task,
        plan: ReadWorkflowPlan,
        results: list[GovernedCapabilityResult],
    ) -> GovernedReadOutcome:
        result = self._review(plan, self._runner.run(plan, results))
        return self._complete(principal, task, result, plan=plan)

    def _finish_failure(
        self,
        principal: Principal,
        task: Task,
        plan: ReadWorkflowPlan,
        exc: BaseException,
    ) -> GovernedReadOutcome:
        cancelled = _is_cancellation(exc)
        result = ReadWorkflowResult(
            state=(
                WorkflowResultState.CANCELLED
                if cancelled
                else WorkflowResultState.FAILED
            ),
            reason="Temporal governed read workflow was cancelled."
            if cancelled
            else "Temporal governed read workflow failed.",
        )
        return self._complete(principal, task, result, plan=plan)

    def _complete(
        self,
        principal: Principal,
        task: Task,
        result: ReadWorkflowResult,
        *,
        plan: ReadWorkflowPlan | None = None,
    ) -> GovernedReadOutcome:
        updated = replace(result, trace_id=task.task_id)
        if self._outcome_recorder is not None:
            self._outcome_recorder(updated.state.value)
        report = ReadWorkflowReport.from_result(
            task.goal,
            updated,
            trace_id=task.task_id,
            plan_provenance=plan.provenance if plan is not None else None,
        )
        self._reports.save(task.owner.org_id, report)
        status = (
            TaskStatus.COMPLETED
            if updated.state is WorkflowResultState.COMPLETED
            else (
                TaskStatus.CANCELLED
                if updated.state is WorkflowResultState.CANCELLED
                else TaskStatus.FAILED
            )
        )
        finished = self._tasks.transition(
            principal,
            task.task_id,
            status,
            expected_version=task.version,
        )
        self._emit(
            principal,
            task.task_id,
            "workflow.finished",
            "allow" if updated.state is WorkflowResultState.COMPLETED else "deny",
            updated.reason or "Governed read workflow completed.",
            payload={"state": updated.state.value, "backend": self._backend},
        )
        return GovernedReadOutcome(finished, updated, report=report)

    def _review(
        self, plan: ReadWorkflowPlan, result: ReadWorkflowResult
    ) -> ReadWorkflowResult:
        if result.state not in {
            WorkflowResultState.COMPLETED,
            WorkflowResultState.PARTIAL,
        }:
            return result
        if self._critic is None:
            # Without a configured critic, completed results keep the accepted
            # critique the report contract expects; partial results stay as-is.
            if result.state is not WorkflowResultState.COMPLETED:
                return result
            critique = WorkflowCritique(
                state=CritiqueState.ACCEPTED,
                reason="Evidence and confidence requirements were satisfied.",
                confidence=result.confidence,
            )
        else:
            critique = self._critic.critique(plan, result)
        if critique.state is CritiqueState.ACCEPTED:
            return replace(result, critique=critique)
        state = (
            WorkflowResultState.BLOCKED
            if critique.state is CritiqueState.REJECTED
            else WorkflowResultState.PARTIAL
        )
        return replace(
            result,
            state=state,
            critique=critique,
            reason=critique.reason,
        )

    def _record_shadow(
        self,
        principal: Principal,
        task_id: str,
        *,
        matched: bool,
        differences: tuple[str, ...],
    ) -> None:
        if self._shadow_recorder is not None:
            self._shadow_recorder(matched, differences)
        self._emit(
            principal,
            task_id,
            "workflow.shadow_verified" if matched else "workflow.shadow_diverged",
            "allow" if matched else "deny",
            "Shadow verification matched legacy outcomes."
            if matched
            else "Shadow verification diverged from legacy outcomes.",
            capability="workflow.shadow",
            payload={"differences": list(differences)},
        )

    def _emit(
        self,
        principal: Principal,
        task_id: str,
        event_type: str,
        decision: str,
        reason: str,
        *,
        capability: str | None = None,
        payload: dict[str, object] | None = None,
    ) -> None:
        self._ledger.append(
            GovernanceEvent(
                org_id=principal.org_id,
                event_type=event_type,
                actor_user_id=principal.user_id,
                decision=decision,
                reason=reason,
                task_id=task_id,
                capability=capability,
                payload=payload or {},
            )
        )


def _is_cancellation(exc: BaseException) -> bool:
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if type(current).__name__ in {"CancelledError", "CanceledError"}:
            return True
        current = current.__cause__ or current.__context__
    return False
