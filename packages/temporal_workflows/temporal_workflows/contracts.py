"""Deterministic contracts for the Temporal governed-read workflow."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from temporalio.common import RetryPolicy

TASK_QUEUE = "orqestra-governed-read"
WORKFLOW_NAME = "GovernedReadWorkflow"
SCHEDULED_WORKFLOW_NAME = "ScheduledGovernedReadWorkflow"
OPERATIONAL_HEALTH_WORKFLOW_NAME = "OperationalHealthWorkflow"
STEP_ACTIVITY_NAME = "execute_step"
TERMINAL_ACTIVITY_NAME = "record_terminal_state"
HEALTH_ACTIVITY_NAME = "run_operational_health"

STEP_START_TO_CLOSE_TIMEOUT = timedelta(seconds=30)
STEP_SCHEDULE_TO_CLOSE_TIMEOUT = timedelta(minutes=10)
STEP_RETRY_POLICY = RetryPolicy(
    maximum_attempts=3,
    initial_interval=timedelta(seconds=1),
    backoff_coefficient=2.0,
    maximum_interval=timedelta(seconds=30),
)
TERMINAL_START_TO_CLOSE_TIMEOUT = timedelta(seconds=10)
TERMINAL_RETRY_POLICY = RetryPolicy(maximum_attempts=3)


def _clean_id(value: str, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty string")
    cleaned = value.strip()
    if ":" in cleaned or any(char.isspace() or ord(char) < 32 for char in cleaned):
        raise ValueError(f"{field_name} must not contain ':' or whitespace")
    return cleaned


def temporal_workflow_id(org_id: str, workflow_id: str) -> str:
    """Derive the Temporal workflow ID from tenant and existing workflow identity.

    The separator is rejected inside both parts, so no tenant or workflow ID
    can spoof another tenant's workflow namespace.
    """
    return f"orqestra:{_clean_id(org_id, 'org_id')}:{_clean_id(workflow_id, 'workflow_id')}"


@dataclass(frozen=True)
class StepRequest:
    """One governed read step, carrying the caller's already-validated arguments."""

    step_id: str
    capability: str
    arguments: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "step_id", _clean_id(self.step_id, "step_id"))
        object.__setattr__(
            self, "capability", _clean_id(self.capability, "capability")
        )
        object.__setattr__(self, "arguments", dict(self.arguments))


@dataclass(frozen=True)
class GovernedWorkflowRequest:
    """Workflow input: tenant, actor, roles, legacy workflow identity, and steps.

    Principal attributes are intentionally not propagated; activities rebuild
    a roles-only principal. Retries therefore cannot widen authority beyond
    the snapshot taken by the authenticated caller.
    """

    org_id: str
    user_id: str
    roles: tuple[str, ...]
    workflow_id: str
    steps: tuple[StepRequest, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "org_id", _clean_id(self.org_id, "org_id"))
        object.__setattr__(self, "user_id", _clean_id(self.user_id, "user_id"))
        object.__setattr__(self, "workflow_id", _clean_id(self.workflow_id, "workflow_id"))
        roles = tuple(sorted({_clean_id(role, "role") for role in self.roles}))
        object.__setattr__(self, "roles", roles)
        steps = tuple(self.steps)
        if not steps:
            raise ValueError("steps must not be empty")
        object.__setattr__(self, "steps", steps)


@dataclass(frozen=True)
class ScheduledReadRequest:
    """Workflow input for one scheduled run of a saved governed read plan."""

    org_id: str
    user_id: str
    roles: tuple[str, ...]
    schedule_id: str
    steps: tuple[StepRequest, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "org_id", _clean_id(self.org_id, "org_id"))
        object.__setattr__(self, "user_id", _clean_id(self.user_id, "user_id"))
        object.__setattr__(
            self, "schedule_id", _clean_id(self.schedule_id, "schedule_id")
        )
        roles = tuple(sorted({_clean_id(role, "role") for role in self.roles}))
        object.__setattr__(self, "roles", roles)
        steps = tuple(self.steps)
        if not steps:
            raise ValueError("steps must not be empty")
        object.__setattr__(self, "steps", steps)


@dataclass(frozen=True)
class OperationalHealthRequest:
    """Input for one scheduled operational health check."""

    org_id: str
    user_id: str
    schedule_id: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "org_id", _clean_id(self.org_id, "org_id"))
        object.__setattr__(self, "user_id", _clean_id(self.user_id, "user_id"))
        object.__setattr__(
            self, "schedule_id", _clean_id(self.schedule_id, "schedule_id")
        )


@dataclass(frozen=True)
class OperationalHealthOutcome:
    """Serializable health findings returned by the operational agent."""

    org_id: str
    stale_sources: int
    audit_chain_ok: bool


@dataclass(frozen=True)
class StepExecutionRequest:
    """Activity input for executing one step idempotently."""

    org_id: str
    user_id: str
    roles: tuple[str, ...]
    workflow_id: str
    step: StepRequest


@dataclass(frozen=True)
class StepOutcome:
    """Serializable step outcome projection returned across the activity boundary.

    Capability values and evidence stay worker-side; PostgreSQL retains the
    business records and report metadata.
    """

    step_id: str
    capability: str
    state: str
    query_hash: str | None = None


@dataclass(frozen=True)
class TerminalStateRequest:
    """Auditable terminal state recorded exactly once per workflow run."""

    org_id: str
    actor_user_id: str
    workflow_id: str
    status: str
    steps_completed: int


class IdempotencyConflict(RuntimeError):
    """Raised when a step-result key is reused for a different request."""


@dataclass(frozen=True, slots=True)
class IdempotencyRecord:
    """A persisted serialized step result bound to its request fingerprint."""

    key: str
    request_hash: str
    response: Any
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def __post_init__(self) -> None:
        if not isinstance(self.key, str) or not self.key.strip():
            raise ValueError("key must be a non-empty string")
        if not isinstance(self.request_hash, str) or not self.request_hash.strip():
            raise ValueError("request_hash must be a non-empty string")
        if self.created_at.tzinfo is None:
            raise ValueError("created_at must include timezone information")


@dataclass(frozen=True)
class GovernedWorkflowOutcome:
    """Terminal workflow result returned to the caller."""

    workflow_id: str
    steps: tuple[StepOutcome, ...]
    terminal_status: str
