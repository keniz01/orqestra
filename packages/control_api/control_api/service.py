"""Goal submission and tenant-scoped report retrieval contracts."""

from __future__ import annotations

import hashlib
import secrets
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol, TypeVar

from execution_kernel import Principal
from governance import GovernanceEvent
from governed_orchestrator import GovernedReadOutcome
from memory_service import MemoryClassification, MemoryRecord
from read_workflows import GovernedContext, ReadWorkflowReport

from .session_store import RedisCommandBackend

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


_ACQUIRE_LEASE_SCRIPT = """
local redis_time = redis.call('TIME')
local now = tonumber(redis_time[1]) * 1000 + math.floor(tonumber(redis_time[2]) / 1000)
local expiry = now + tonumber(ARGV[1])
local capacity = tonumber(ARGV[2])
local token = ARGV[3]
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now)
if redis.call('ZCARD', KEYS[1]) >= capacity then
  redis.call('EXPIRE', KEYS[1], ARGV[4])
  return 0
end
redis.call('ZADD', KEYS[1], 'NX', expiry, token)
redis.call('EXPIRE', KEYS[1], ARGV[4])
return 1
"""

_RELEASE_LEASE_SCRIPT = """
local token = ARGV[1]
local removed = redis.call('ZREM', KEYS[1], token)
if redis.call('ZCARD', KEYS[1]) == 0 then
  redis.call('DEL', KEYS[1])
end
return removed
"""


class RedisTenantExecutionQuota:
    """A tenant-scoped lease semaphore shared by all control replicas."""

    def __init__(
        self,
        backend: RedisCommandBackend,
        max_concurrent: int,
        *,
        lease_ttl_seconds: int = 300,
        key_prefix: str = "orqestra:execution-quota:",
    ) -> None:
        if max_concurrent < 1:
            raise ValueError("max_concurrent must be positive")
        if lease_ttl_seconds < 1:
            raise ValueError("lease_ttl_seconds must be positive")
        if not key_prefix:
            raise ValueError("key_prefix must not be empty")
        self._backend = backend
        self._max_concurrent = max_concurrent
        self._lease_ttl_seconds = lease_ttl_seconds
        self._key_prefix = key_prefix

    def run(self, org_id: str, operation: Callable[[], _T]) -> _T:
        if not isinstance(org_id, str) or not org_id.strip():
            raise ValueError("org_id must be a non-empty string")
        token = self.acquire(org_id)
        try:
            return operation()
        finally:
            self.release(org_id, token)

    def acquire(self, org_id: str) -> str:
        if not isinstance(org_id, str) or not org_id.strip():
            raise ValueError("org_id must be a non-empty string")
        token = secrets.token_urlsafe(32)
        key = self._key(org_id)
        try:
            result = self._backend.eval(
                _ACQUIRE_LEASE_SCRIPT,
                1,
                key,
                self._lease_ttl_seconds * 1_000,
                self._max_concurrent,
                token,
                self._lease_ttl_seconds * 2,
            )
        except Exception as exc:
            raise TenantExecutionQuotaExceeded(
                "Tenant execution quota is unavailable."
            ) from exc
        if _redis_integer(result) == 1:
            return token
        if _redis_integer(result) == 0:
            raise TenantExecutionQuotaExceeded("Tenant execution quota exceeded.")
        raise TenantExecutionQuotaExceeded(
            "Tenant execution quota returned an invalid response."
        )

    def release(self, org_id: str, token: str) -> None:
        if not isinstance(org_id, str) or not org_id.strip():
            raise ValueError("org_id must be a non-empty string")
        if not isinstance(token, str) or not token:
            raise ValueError("token must be a non-empty string")
        try:
            released = self._backend.eval(
                _RELEASE_LEASE_SCRIPT,
                1,
                self._key(org_id),
                token,
            )
        except Exception as exc:
            raise RuntimeError("Tenant execution lease cleanup failed.") from exc
        if _redis_integer(released) not in (0, 1):
            raise RuntimeError("Tenant execution lease returned an invalid response.")

    def _key(self, org_id: str) -> str:
        tenant_hash = hashlib.sha256(org_id.encode("utf-8")).hexdigest()
        return f"{self._key_prefix}{tenant_hash}"


def _redis_integer(value: object) -> int | None:
    if type(value) is int:
        return value
    if type(value) is bytes:
        try:
            return int(value)
        except ValueError:
            return None
    if type(value) is str and value in {"0", "1"}:
        return int(value)
    return None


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
        execution_quota: TenantExecutionQuota | RedisTenantExecutionQuota | None = None,
    ) -> None:
        self._service = service
        self._context_provider = context_provider
        self._canceller = canceller
        self._audit_reader = audit_reader
        self._memory_reader = memory_reader
        self._execution_quota = execution_quota or TenantExecutionQuota(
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
