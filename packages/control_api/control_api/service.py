"""Goal submission and tenant-scoped report retrieval contracts."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol, TypeVar

from execution_kernel import Principal
from governance import GovernanceEvent
from governed_orchestrator import GovernedReadOutcome
from memory_service import MemoryClassification, MemoryRecord
from read_workflows import GovernedContext, ReadWorkflowReport

_T = TypeVar("_T")


class TenantExecutionQuotaExceeded(RuntimeError):
    """Raised when a tenant has no execution capacity available."""


class TenantExecutionQuota:
    """Bound in-process execution concurrency independently for each tenant."""

    def __init__(self, max_concurrent: int) -> None:
        if max_concurrent < 1:
            raise ValueError("max_concurrent must be positive")
        self._max_concurrent = max_concurrent
        self._lock = threading.Lock()
        self._slots: dict[str, tuple[threading.BoundedSemaphore, int]] = {}

    def run(self, org_id: str, operation: Callable[[], _T]) -> _T:
        if not isinstance(org_id, str) or not org_id.strip():
            raise ValueError("org_id must be a non-empty string")
        with self._lock:
            semaphore, active = self._slots.get(
                org_id, (threading.BoundedSemaphore(self._max_concurrent), 0)
            )
            if not semaphore.acquire(blocking=False):
                raise TenantExecutionQuotaExceeded(
                    "Tenant execution quota exceeded."
                )
            self._slots[org_id] = (semaphore, active + 1)
        try:
            return operation()
        finally:
            with self._lock:
                semaphore.release()
                _, active = self._slots[org_id]
                if active == 1:
                    del self._slots[org_id]
                else:
                    self._slots[org_id] = (semaphore, active - 1)


def _required_text(value: str, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty string")
    return value.strip()


@dataclass(frozen=True, slots=True)
class GoalRequest:
    """A user goal; context is assembled by a trusted server-side provider."""

    goal: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "goal", _required_text(self.goal, "goal"))


@dataclass(frozen=True, slots=True)
class TimelineStep:
    """One planned step and its durable execution status."""

    step_id: str
    capability: str
    status: str
    observed_at: str | None = None


@dataclass(frozen=True, slots=True)
class WorkflowTimeline:
    """Durable plan/step state for polling a workflow in flight."""

    trace_id: str
    task_status: str
    version: int
    steps: tuple[TimelineStep, ...]
    updated_at: str
    report_state: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "steps", tuple(self.steps))


@dataclass(frozen=True, slots=True)
class GoalResponse:
    """The durable trace and report returned by a governed goal execution."""

    trace_id: str
    report: ReadWorkflowReport

    def __post_init__(self) -> None:
        object.__setattr__(self, "trace_id", _required_text(self.trace_id, "trace_id"))
        if self.report.trace_id != self.trace_id:
            raise ValueError("report trace_id must match response trace_id")


class GovernedWorkflowRunner(Protocol):
    """Run a goal to a durable outcome (legacy service or Temporal backend)."""

    def run_goal(
        self, principal: Principal, goal: str, context: GovernedContext
    ) -> GovernedReadOutcome:
        """Execute one goal within the principal's tenant."""

    def report_for(
        self, principal: Principal, trace_id: str
    ) -> ReadWorkflowReport | None:
        """Replay a report only within the principal's tenant."""

    def reports_for(
        self, principal: Principal, *, limit: int = 20
    ) -> tuple[ReadWorkflowReport, ...]:
        """List recent reports within the principal's tenant."""

    def timeline_for(
        self, principal: Principal, trace_id: str
    ) -> WorkflowTimeline | None:
        """Return durable plan and step status for one tenant workflow."""

    def resume(
        self, principal: Principal, trace_id: str
    ) -> GovernedReadOutcome:
        """Resume a workflow that is waiting for an approval decision."""


class ReadContextProvider(Protocol):
    """Build policy-filtered context without accepting client-supplied secrets."""

    def build(self, principal: Principal, goal: str) -> GovernedContext:
        """Return tenant-scoped context for a validated goal."""


class GovernedReadControl:
    """Expose the first product boundary without exposing orchestration internals."""

    def __init__(
        self,
        service: GovernedWorkflowRunner,
        context_provider: ReadContextProvider,
        *,
        canceller: Callable[[Principal, str], None] | None = None,
        audit_reader: Callable[[Principal, int], tuple[GovernanceEvent, ...]]
        | None = None,
        memory_reader: Callable[[Principal, int], tuple[MemoryRecord, ...]]
        | None = None,
        max_concurrent_executions_per_tenant: int = 4,
    ) -> None:
        self._service = service
        self._context_provider = context_provider
        self._canceller = canceller
        self._audit_reader = audit_reader
        self._memory_reader = memory_reader
        self._execution_quota = TenantExecutionQuota(
            max_concurrent_executions_per_tenant
        )

    def submit(self, principal: Principal, request: GoalRequest) -> GoalResponse:
        def _submit() -> GoalResponse:
            context = self._context_provider.build(principal, request.goal)
            outcome = self._service.run_goal(principal, request.goal, context)
            return self._response(outcome)

        return self._execution_quota.run(principal.org_id, _submit)

    def cancel(self, principal: Principal, trace_id: str) -> None:
        """Request cancellation of a workflow owned by this tenant."""
        if self._canceller is None:
            raise RuntimeError("Workflow cancellation is not configured.")
        self._canceller(principal, _required_text(trace_id, "trace_id"))

    def resume(self, principal: Principal, trace_id: str) -> GoalResponse:
        """Resume a workflow parked on an approval decision."""
        normalized_trace_id = _required_text(trace_id, "trace_id")
        return self._execution_quota.run(
            principal.org_id,
            lambda: self._response(
                self._service.resume(principal, normalized_trace_id)
            ),
        )

    def report_for(
        self, principal: Principal, trace_id: str
    ) -> ReadWorkflowReport | None:
        trace_id = _required_text(trace_id, "trace_id")
        return self._service.report_for(principal, trace_id)

    def reports_for(
        self, principal: Principal, *, limit: int = 20
    ) -> tuple[ReadWorkflowReport, ...]:
        if limit < 1 or limit > 100:
            raise ValueError("limit must be between 1 and 100")
        return self._service.reports_for(principal, limit=limit)

    def timeline_for(
        self, principal: Principal, trace_id: str
    ) -> WorkflowTimeline | None:
        return self._service.timeline_for(
            principal, _required_text(trace_id, "trace_id")
        )

    def audit_events(
        self, principal: Principal, *, limit: int = 100
    ) -> tuple[GovernanceEvent, ...]:
        if limit < 1 or limit > 500:
            raise ValueError("limit must be between 1 and 500")
        if self._audit_reader is None:
            raise RuntimeError("Audit export is not configured.")
        return self._audit_reader(principal, limit)

    def memory_records(
        self, principal: Principal, *, limit: int = 100
    ) -> tuple[MemoryRecord, ...]:
        if limit < 1 or limit > 100:
            raise ValueError("limit must be between 1 and 100")
        if self._memory_reader is None:
            raise RuntimeError("Memory surface is not configured.")
        records = self._memory_reader(principal, 100)
        return tuple(
            record
            for record in records
            if record.classification
            in {MemoryClassification.PUBLIC, MemoryClassification.INTERNAL}
        )[:limit]

    @staticmethod
    def _response(outcome: GovernedReadOutcome) -> GoalResponse:
        if outcome.report is None:
            raise RuntimeError("Completed goal execution did not produce a report.")
        return GoalResponse(trace_id=outcome.task.task_id, report=outcome.report)
