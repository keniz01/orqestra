from __future__ import annotations

import asyncio
import hashlib
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from connector_execution import (
    AsyncHttpApiConnector,
    ConnectorBinding,
    ConnectorBindingRegistry,
    ConnectorIdentity,
    ConnectorRegistry,
    EgressPolicy,
    ExecutionRequest,
    ExecutionTimeout,
    GovernedConnectorRunner,
    SecretReference,
)
from execution_kernel import (
    DecisionProvenance,
    OpaPolicyEvaluator,
    PolicyDecision,
    PolicyDecisionResponse,
    Principal,
)
from read_workflows import (
    CapabilityResultState,
    DeterministicReadWorkflowPlanner,
    Evidence,
    EvidenceCritic,
    GovernedCapabilityResult,
    GovernedContext,
    NarrowingReadWorkflowReplanner,
    ReadPlanStep,
    ReadWorkflowPlan,
    WorkflowResultState,
    serialize_governed_capability_result,
)
from task_runtime import PlanStep, Task, TaskStatus
from task_runtime.store import (
    InvalidTaskTransition,
    TaskConflict,
    TaskNotFound,
    TaskScopeError,
)
from temporal_workflows import IdempotencyRecord, StepOutcome


class _FakeIdempotencyStore:
    """Test fake implementing the StepIdempotencyStore protocol."""

    def __init__(self) -> None:
        self._records: dict[tuple[str, str], IdempotencyRecord] = {}

    def get(self, org_id: str, key: str) -> IdempotencyRecord | None:
        from copy import deepcopy

        record = self._records.get((org_id, key))
        return deepcopy(record) if record is not None else None

    def execute(self, org_id, key, request_hash, operation):
        from copy import deepcopy

        from temporal_workflows import IdempotencyConflict

        existing = self._records.get((org_id, key))
        if existing is not None:
            if existing.request_hash != request_hash:
                raise IdempotencyConflict("key reused for a different request")
            return deepcopy(existing.response)
        response = operation()
        self._records[(org_id, key)] = IdempotencyRecord(
            key=key, request_hash=request_hash, response=deepcopy(response)
        )
        return deepcopy(response)

from control_api import GoalRequest, GovernedReadControl
from control_api.settings import TemporalSettings, temporal_settings_from_environment
from control_api.temporal_runtime import (
    TemporalRuntime,
    TemporalRuntimeUnavailableError,
)
from control_api.temporal_service import WorkflowBackendService



# Explicit test fixture (Wave 3-C): recording governance-event sink.
# Ledger authority is covered by live PostgreSQL tests in governance/.
class _FakeLedger:
    def __init__(self) -> None:
        self._events: list = []

    def append(self, event) -> None:
        self._events.append(event)

    def events_for(self, principal, *, task_id=None):
        return tuple(
            e for e in self._events
            if e.org_id == principal.org_id and (task_id is None or e.task_id == task_id)
        )


# Explicit test fixtures (Wave 3-C): minimal TaskRepository/WorkflowReportStore
# doubles for adapter-logic tests. Persistence authority is covered by live
# PostgreSQL tests (governed_orchestrator/tests/test_postgres_store.py).
_TRANSITIONS = {
    TaskStatus.PENDING: frozenset({TaskStatus.RUNNING, TaskStatus.CANCELLED}),
    TaskStatus.RUNNING: frozenset({
        TaskStatus.WAITING_APPROVAL, TaskStatus.COMPLETED,
        TaskStatus.FAILED, TaskStatus.CANCELLED,
    }),
    TaskStatus.WAITING_APPROVAL: frozenset({TaskStatus.RUNNING, TaskStatus.CANCELLED}),
    TaskStatus.FAILED: frozenset({TaskStatus.RUNNING, TaskStatus.CANCELLED}),
    TaskStatus.COMPLETED: frozenset(),
    TaskStatus.CANCELLED: frozenset(),
}


class _FakeTaskStore:
    def __init__(self) -> None:
        self._tasks: dict[str, Task] = {}

    def create(self, principal, goal, steps):
        task = Task(
            task_id=str(uuid4()), owner=principal, goal=goal, steps=tuple(steps)
        )
        self._tasks[task.task_id] = task
        return task

    def get(self, principal, task_id):
        task = self._tasks.get(task_id)
        if task is None:
            raise TaskNotFound("Task was not found.")
        if task.owner.org_id != principal.org_id or task.owner.user_id != principal.user_id:
            raise TaskScopeError("Task is not available to this principal.")
        return task

    def transition(self, principal, task_id, target, *, expected_version):
        current = self.get(principal, task_id)
        if current.version != expected_version:
            raise TaskConflict("Task version is stale.")
        if target not in _TRANSITIONS[current.status]:
            raise InvalidTaskTransition(
                f"Cannot transition task from {current.status} to {target}."
            )
        updated = current.with_status(target)
        self._tasks[task_id] = updated
        return updated


class _FakeReportStore:
    def __init__(self) -> None:
        self._reports: dict[tuple[str, str], object] = {}

    def save(self, org_id, report) -> None:
        self._reports[(org_id, report.trace_id)] = report

    def get(self, org_id, trace_id):
        return self._reports.get((org_id, trace_id))

    def list(self, org_id, *, limit=20):
        return tuple(
            r for (org, _), r in self._reports.items() if org == org_id
        )[:limit]


def principal() -> Principal:
    return Principal(user_id="user-1", org_id="org-1", roles=frozenset({"viewer"}))


def succeeded(
    step: ReadPlanStep,
    value: object = {"rows": 1},
    confidence: float | None = 0.9,
) -> GovernedCapabilityResult:
    return GovernedCapabilityResult(
        step_id=step.step_id,
        capability=step.capability,
        state=CapabilityResultState.SUCCEEDED,
        value=value,
        evidence=(
            Evidence(
                source="warehouse",
                reference="table:revenue",
                capability=step.capability,
                observed_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
                query_hash=f"hash-{step.step_id}",
            ),
        ),
        confidence=confidence,
        query_hash=f"hash-{step.step_id}",
    )


class FakeExecutor:
    def __init__(self, *, deny: bool = False) -> None:
        self.calls: list[tuple[str, str]] = []
        self.deny = deny

    def execute(self, principal, task_id, step):
        self.calls.append((task_id, step.step_id))
        if self.deny:
            raise PermissionError("denied by policy")
        return succeeded(step)


class FakeStepResults:
    def __init__(self) -> None:
        self.records: dict[tuple[str, str], IdempotencyRecord] = {}

    def put(self, org_id: str, workflow_id: str, result: GovernedCapabilityResult) -> None:
        key = f"{workflow_id}:{result.step_id}"
        self.records[(org_id, key)] = IdempotencyRecord(
            key=key,
            request_hash="hash-request",
            response=serialize_governed_capability_result(result),
        )

    def get(self, org_id: str, key: str) -> IdempotencyRecord | None:
        return self.records.get((org_id, key))


class FakeRuntime:
    def __init__(
        self,
        step_results: FakeStepResults,
        *,
        available: bool = True,
        temporal_state: str = "succeeded",
        fail: bool = False,
        confidences: list[float | None] | None = None,
    ) -> None:
        self.step_results = step_results
        self.available = available
        self.temporal_state = temporal_state
        self.fail = fail
        self.confidences = confidences
        self.cancelled: list[tuple[str, str]] = []
        self.runs: list[str] = []

    def run_workflow(self, principal, workflow_id, steps):
        self.runs.append(workflow_id)
        if self.fail or not self.available:
            raise RuntimeError("temporal unavailable")
        outcomes = []
        for step in steps:
            confidence = (
                self.confidences.pop(0)
                if self.confidences
                else 0.9
            )
            result = succeeded(step, value={"source": "temporal"}, confidence=confidence)
            self.step_results.put(principal.org_id, workflow_id, result)
            outcomes.append(
                StepOutcome(
                    step_id=step.step_id,
                    capability=step.capability,
                    state=self.temporal_state,
                    query_hash=result.query_hash,
                )
            )
        from temporal_workflows import GovernedWorkflowOutcome

        return GovernedWorkflowOutcome(
            workflow_id=workflow_id,
            steps=tuple(outcomes),
            terminal_status="completed",
        )

    def cancel(self, org_id: str, workflow_id: str) -> None:
        self.cancelled.append((org_id, workflow_id))


class _ExecutingRuntime:
    """Test stand-in for the worker executing the injected governed capability."""

    def __init__(self, executor, step_results: FakeStepResults) -> None:
        self._executor = executor
        self._step_results = step_results

    def run_workflow(self, principal, workflow_id, steps):
        outcomes = []
        for step in steps:
            result = self._executor.execute(principal, workflow_id, step)
            self._step_results.put(principal.org_id, workflow_id, result)
            outcomes.append(
                StepOutcome(
                    step_id=step.step_id,
                    capability=step.capability,
                    state=result.state.value,
                    query_hash=result.query_hash,
                )
            )
        from temporal_workflows import GovernedWorkflowOutcome

        return GovernedWorkflowOutcome(
            workflow_id=workflow_id,
            steps=tuple(outcomes),
            terminal_status="completed",
        )

    def cancel(self, org_id: str, workflow_id: str) -> None:
        raise AssertionError("cancel not used in this test")


def make_service(
    *,
    backend: str,
    runtime: FakeRuntime,
    step_results: FakeStepResults,
    executor: FakeExecutor,
    planner=None,
    ledger: _FakeLedger,
    recorder: list[tuple[bool, tuple[str, ...]]] | None = None,
    critic=None,
    replanner=None,
    max_replans: int = 1,
    approvals=None,
    approval_required: frozenset[str] = frozenset(),
    approval_ttl_seconds: int = 3_600,
) -> tuple[WorkflowBackendService, _FakeTaskStore, _FakeReportStore]:
    tasks = _FakeTaskStore()
    reports = _FakeReportStore()
    service = WorkflowBackendService(
        backend=backend,
        planner=planner or DeterministicReadWorkflowPlanner(),
        runtime=runtime,  # type: ignore[arg-type]
        tasks=tasks,
        reports=reports,
        step_results=step_results,
        ledger=ledger,
        executor=executor,
        critic=critic,
        replanner=replanner,
        max_replans=max_replans,
        approvals=approvals,
        approval_required=approval_required,
        approval_ttl_seconds=approval_ttl_seconds,
        shadow_recorder=(
            (lambda matched, diffs: recorder.append((matched, diffs)))
            if recorder is not None
            else None
        ),
    )
    return service, tasks, reports


class _HttpPlanner:
    def plan_for(self, principal, goal, context):
        assert context.tenant_id == principal.org_id
        return ReadWorkflowPlan(
            goal=goal,
            steps=(
                ReadPlanStep(
                    "read-orders",
                    "data.plan_read_query",
                    {"resource": "orders"},
                ),
            ),
        )


class _HttpTransport:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def get(self, url, *, headers, timeout, max_bytes):
        self.calls.append(
            {
                "url": url,
                "headers": dict(headers),
                "timeout": timeout,
                "max_bytes": max_bytes,
            }
        )
        return 200, b'[{"id": 7, "status": "ready"}]'


class _ConnectorCapabilityExecutor:
    def __init__(self, runner: GovernedConnectorRunner) -> None:
        self._runner = runner

    def execute(self, principal, task_id, step):
        request = ExecutionRequest(
            principal=principal,
            database_id="analytics",
            statement="/v1/orders",
            task_id=task_id,
        )
        result = asyncio.run(
            self._runner.run(request, timeout=ExecutionTimeout(1))
        )
        query_hash = hashlib.sha256(
            request.statement.encode("utf-8")
        ).hexdigest()
        return GovernedCapabilityResult(
            step_id=step.step_id,
            capability=step.capability,
            state=CapabilityResultState.SUCCEEDED,
            value=result.rows,
            evidence=(
                Evidence(
                    source="http-api",
                    reference="https://api.example.test/v1/orders",
                    capability=step.capability,
                    query_hash=query_hash,
                ),
            ),
            confidence=1.0,
            query_hash=query_hash,
        )


class _AllowHttpPolicy:
    def evaluate(self, request):
        assert request.capability == "data.execute_read_query"
        assert request.principal.org_id == "org-1"
        assert request.database_id == "analytics"
        return PolicyDecision(True, "Allowed by test policy.")


class _OpaAllowHttpService:
    def __init__(self) -> None:
        self.requests = []

    def decide(self, request):
        self.requests.append(request)
        assert request.tenant_id == "org-1"
        assert request.database_id == "analytics"
        assert request.connector_id == "http"
        assert request.action == "read"
        assert request.purpose == "connector_execution"
        return PolicyDecisionResponse(
            allowed=True,
            reason="Allowed by OPA test policy.",
            provenance=DecisionProvenance(
                source="opa",
                policy_version="test-policy-v1",
                decision_id="decision-http-read",
                evaluated_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
                tenant_id=request.tenant_id,
            ),
        )


def test_control_service_reaches_http_connector_through_governed_workflow_path():
    transport = _HttpTransport()
    connector_events = []
    connector_runner = GovernedConnectorRunner(
        policy=_AllowHttpPolicy(),
        bindings=ConnectorBindingRegistry(
            {
                ("org-1", "analytics"): ConnectorBinding(
                    ConnectorIdentity("org-1", "analytics", "http"),
                    "https://api.example.test",
                    SecretReference("connectors/org-1/analytics"),
                    EgressPolicy(allowed_hosts=frozenset({"api.example.test"})),
                )
            }
        ),
        audit_sink=connector_events.append,
        connectors=ConnectorRegistry(
            [AsyncHttpApiConnector(transport=transport)]
        ),
    )
    step_results = FakeStepResults()
    runtime = FakeRuntime(step_results)
    shadow_results = []
    service, _tasks, _reports = make_service(
        backend="shadow",
        runtime=runtime,
        step_results=step_results,
        executor=_ConnectorCapabilityExecutor(connector_runner),
        planner=_HttpPlanner(),
        ledger=_FakeLedger(),
        recorder=shadow_results,
    )
    principal_value = principal()
    control = GovernedReadControl(
        service,
        type(
            "ContextProvider",
            (),
            {"build": lambda _self, _principal, _goal: GovernedContext("org-1", ())},
        )(),
    )

    response = control.submit(principal_value, GoalRequest("show orders"))

    assert response.report.state is WorkflowResultState.COMPLETED
    assert response.report.values == {
        "read-orders": ({"id": 7, "status": "ready"},)
    }
    assert transport.calls[0]["url"] == "https://api.example.test/v1/orders"
    assert [event.decision for event in connector_events] == ["allow", "allow"]
    assert [event.event_type for event in connector_events] == [
        "capability_decision",
        "capability_executed",
    ]
    assert all(event.task_id == response.trace_id for event in connector_events)
    assert shadow_results == [(True, ())]


def test_control_service_temporal_workflow_reaches_http_connector_through_opa():
    transport = _HttpTransport()
    connector_events = []
    policy_service = _OpaAllowHttpService()
    connector_runner = GovernedConnectorRunner(
        policy=OpaPolicyEvaluator(policy_service),
        bindings=ConnectorBindingRegistry(
            {
                ("org-1", "analytics"): ConnectorBinding(
                    ConnectorIdentity("org-1", "analytics", "http"),
                    "https://api.example.test",
                    SecretReference("connectors/org-1/analytics"),
                    EgressPolicy(allowed_hosts=frozenset({"api.example.test"})),
                )
            }
        ),
        audit_sink=connector_events.append,
        connectors=ConnectorRegistry([AsyncHttpApiConnector(transport=transport)]),
    )
    step_results = FakeStepResults()
    executor = _ConnectorCapabilityExecutor(connector_runner)
    runtime = _ExecutingRuntime(executor, step_results)
    service, _tasks, _reports = make_service(
        backend="temporal",
        runtime=runtime,  # type: ignore[arg-type]
        step_results=step_results,
        executor=executor,  # type: ignore[arg-type]
        planner=_HttpPlanner(),
        ledger=_FakeLedger(),
    )
    control = GovernedReadControl(
        service,
        type(
            "ContextProvider",
            (),
            {"build": lambda _self, _principal, _goal: GovernedContext("org-1", ())},
        )(),
    )

    response = control.submit(principal(), GoalRequest("show orders"))

    assert response.report.state is WorkflowResultState.COMPLETED
    assert response.report.values == {
        "read-orders": ({"id": 7, "status": "ready"},)
    }
    assert transport.calls[0]["url"] == "https://api.example.test/v1/orders"
    assert len(policy_service.requests) == 1
    assert policy_service.requests[0].task_id == response.trace_id
    assert [event.decision for event in connector_events] == ["allow", "allow"]
    assert [event.event_type for event in connector_events] == [
        "capability_decision",
        "capability_executed",
    ]
    assert all(event.org_id == "org-1" for event in connector_events)
    assert all(event.task_id == response.trace_id for event in connector_events)
    assert step_results.get("org-1", f"{response.trace_id}:read-orders") is not None


def test_temporal_mode_returns_temporal_assembled_report() -> None:
    step_results = FakeStepResults()
    runtime = FakeRuntime(step_results)
    executor = FakeExecutor()
    service, tasks, _reports = make_service(
        backend="temporal",
        runtime=runtime,
        step_results=step_results,
        executor=executor,
        ledger=_FakeLedger(),
    )

    outcome = service.run_goal(
        principal(), "show revenue", GovernedContext("org-1", ())
    )

    assert outcome.report is not None
    assert outcome.report.state is WorkflowResultState.COMPLETED
    assert outcome.report.values == {"discover": {"source": "temporal"}}
    assert executor.calls == []  # temporal worker executed, not process-local
    assert tasks.get(principal(), outcome.task.task_id).status is TaskStatus.COMPLETED


class FakeApprovals:
    def __init__(self) -> None:
        self.created: list[tuple[str, str]] = []
        self.approved: set[tuple[str, str]] = set()

    def ensure_pending(self, principal, *, task_id, capability, reason, ttl_seconds):
        from types import SimpleNamespace

        key = (task_id, capability)
        if key not in self.created:
            self.created.append(key)
        return SimpleNamespace(
            approval_id=f"approval-{self.created.index(key) + 1}",
            task_id=task_id,
            capability=capability,
        )

    def is_approved(self, principal, *, task_id, capability):
        return (task_id, capability) in self.approved


def test_approval_required_parks_the_workflow_until_decided() -> None:
    step_results = FakeStepResults()
    runtime = FakeRuntime(step_results)
    approvals = FakeApprovals()
    service, _tasks, _reports = make_service(
        backend="temporal",
        runtime=runtime,
        step_results=step_results,
        executor=FakeExecutor(),
        ledger=_FakeLedger(),
        approvals=approvals,
        approval_required=frozenset({"catalog.search_semantic_metadata"}),
    )

    blocked = service.run_goal(
        principal(), "show revenue", GovernedContext("org-1", ())
    )

    assert runtime.runs == []
    assert blocked.task.status is TaskStatus.WAITING_APPROVAL
    assert blocked.report is not None
    assert blocked.report.state is WorkflowResultState.BLOCKED
    assert blocked.report.values["approval_id"] == "approval-1"

    approvals.approved.add(
        (blocked.task.task_id, "catalog.search_semantic_metadata")
    )
    resumed = service.resume(principal(), blocked.task.task_id)

    assert runtime.runs
    assert resumed.task.status is TaskStatus.COMPLETED
    assert resumed.report is not None
    assert resumed.report.state is WorkflowResultState.COMPLETED


def test_resume_requires_an_active_approval_and_waiting_task() -> None:
    step_results = FakeStepResults()
    runtime = FakeRuntime(step_results)
    approvals = FakeApprovals()
    service, _tasks, _reports = make_service(
        backend="temporal",
        runtime=runtime,
        step_results=step_results,
        executor=FakeExecutor(),
        ledger=_FakeLedger(),
        approvals=approvals,
        approval_required=frozenset({"catalog.search_semantic_metadata"}),
    )
    blocked = service.run_goal(
        principal(), "show revenue", GovernedContext("org-1", ())
    )

    with pytest.raises(PermissionError):
        service.resume(principal(), blocked.task.task_id)
    assert runtime.runs == []

    approvals.approved.add(
        (blocked.task.task_id, "catalog.search_semantic_metadata")
    )
    service.resume(principal(), blocked.task.task_id)
    with pytest.raises(ValueError, match="not waiting"):
        service.resume(principal(), blocked.task.task_id)


def test_approval_required_without_a_configured_plane_fails_closed() -> None:
    step_results = FakeStepResults()
    service, _tasks, _reports = make_service(
        backend="temporal",
        runtime=FakeRuntime(step_results),
        step_results=step_results,
        executor=FakeExecutor(),
        ledger=_FakeLedger(),
        approval_required=frozenset({"catalog.search_semantic_metadata"}),
    )

    with pytest.raises(PermissionError, match="not configured"):
        service.run_goal(principal(), "show revenue", GovernedContext("org-1", ()))


def test_partial_result_is_replanned_once_and_then_completes() -> None:
    step_results = FakeStepResults()
    runtime = FakeRuntime(step_results, confidences=[None, 0.9])
    service, _tasks, _reports = make_service(
        backend="temporal",
        runtime=runtime,
        step_results=step_results,
        executor=FakeExecutor(),
        ledger=_FakeLedger(),
        critic=EvidenceCritic(),
        replanner=NarrowingReadWorkflowReplanner(),
    )

    outcome = service.run_goal(
        principal(), "show revenue", GovernedContext("org-1", ())
    )

    assert len(runtime.runs) == 2
    assert outcome.report is not None
    assert outcome.report.state is WorkflowResultState.COMPLETED


def test_replanning_stays_bounded_when_the_result_keeps_needing_review() -> None:
    step_results = FakeStepResults()
    runtime = FakeRuntime(step_results, confidences=[None, None, None])
    service, _tasks, _reports = make_service(
        backend="temporal",
        runtime=runtime,
        step_results=step_results,
        executor=FakeExecutor(),
        ledger=_FakeLedger(),
        critic=EvidenceCritic(),
        replanner=NarrowingReadWorkflowReplanner(),
        max_replans=1,
    )

    outcome = service.run_goal(
        principal(), "show revenue", GovernedContext("org-1", ())
    )

    assert len(runtime.runs) == 2
    assert outcome.report is not None
    assert outcome.report.state is WorkflowResultState.PARTIAL


def test_shadow_mode_returns_legacy_result_and_records_match() -> None:
    step_results = FakeStepResults()
    runtime = FakeRuntime(step_results)
    recorder: list[tuple[bool, tuple[str, ...]]] = []
    ledger = _FakeLedger()
    service, _tasks, _reports = make_service(
        backend="shadow",
        runtime=runtime,
        step_results=step_results,
        executor=FakeExecutor(),
        ledger=ledger,
        recorder=recorder,
    )

    outcome = service.run_goal(
        principal(), "show revenue", GovernedContext("org-1", ())
    )

    assert outcome.report is not None
    assert outcome.report.state is WorkflowResultState.COMPLETED
    assert outcome.report.values == {"discover": {"rows": 1}}  # legacy authoritative
    assert recorder == [(True, ())]
    assert any(
        e.event_type == "workflow.shadow_verified"
        for e in ledger.events_for(principal())
    )


def test_shadow_mode_records_divergence_and_still_returns_legacy() -> None:
    step_results = FakeStepResults()
    runtime = FakeRuntime(step_results, temporal_state="failed")
    recorder: list[tuple[bool, tuple[str, ...]]] = []
    ledger = _FakeLedger()
    service, _tasks, _reports = make_service(
        backend="shadow",
        runtime=runtime,
        step_results=step_results,
        executor=FakeExecutor(),
        ledger=ledger,
        recorder=recorder,
    )

    outcome = service.run_goal(
        principal(), "show revenue", GovernedContext("org-1", ())
    )

    assert outcome.report is not None
    assert outcome.report.state is WorkflowResultState.COMPLETED
    assert recorder and recorder[0][0] is False
    assert any(
        e.event_type == "workflow.shadow_diverged"
        for e in ledger.events_for(principal())
    )


def test_temporal_failure_produces_failed_report_not_success_shape() -> None:
    step_results = FakeStepResults()
    runtime = FakeRuntime(step_results, fail=True)
    service, tasks, _reports = make_service(
        backend="temporal",
        runtime=runtime,
        step_results=step_results,
        executor=FakeExecutor(),
        ledger=_FakeLedger(),
    )

    outcome = service.run_goal(
        principal(), "show revenue", GovernedContext("org-1", ())
    )

    assert outcome.report is not None
    assert outcome.report.state is WorkflowResultState.FAILED
    assert tasks.get(principal(), outcome.task.task_id).status is TaskStatus.FAILED


def test_backend_cancel_delegates_with_principal_tenant() -> None:
    step_results = FakeStepResults()
    runtime = FakeRuntime(step_results)
    service, tasks, _reports = make_service(
        backend="temporal",
        runtime=runtime,
        step_results=step_results,
        executor=FakeExecutor(),
        ledger=_FakeLedger(),
    )
    task = tasks.create(
        principal(),
        "goal",
        [PlanStep("s1", "catalog.search_semantic_metadata", {})],
    )
    task = tasks.transition(
        principal(), task.task_id, TaskStatus.RUNNING, expected_version=task.version
    )

    service.cancel(principal(), task.task_id)

    assert runtime.cancelled == [("org-1", task.task_id)]
    assert tasks.get(principal(), task.task_id).status is TaskStatus.CANCELLED


# -- settings -----------------------------------------------------------------


def _clear_temporal_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "ORQESTRA_WORKFLOW_BACKEND",
        "ORQESTRA_TEMPORAL_ADDRESS",
        "ORQESTRA_TEMPORAL_NAMESPACE",
        "ORQESTRA_TEMPORAL_TASK_QUEUE",
        "ORQESTRA_TEMPORAL_TLS",
        "ORQESTRA_TEMPORAL_API_KEY",
        "ORQESTRA_TEMPORAL_API_KEY_FILE",
        "ORQESTRA_ENVIRONMENT",
    ):
        monkeypatch.delenv(name, raising=False)


def test_workflow_backend_defaults_to_temporal(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_temporal_env(monkeypatch)
    settings = temporal_settings_from_environment()
    assert settings.backend == "temporal"
    assert settings.enabled is True
    assert settings.address == "localhost:7233"


def test_unknown_workflow_backend_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_temporal_env(monkeypatch)
    monkeypatch.setenv("ORQESTRA_WORKFLOW_BACKEND", "carrier-pigeon")
    with pytest.raises(ValueError, match="not allowlisted"):
        temporal_settings_from_environment()


def test_production_temporal_requires_tls_or_api_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_temporal_env(monkeypatch)
    monkeypatch.setenv("ORQESTRA_ENVIRONMENT", "production")
    monkeypatch.setenv("ORQESTRA_WORKFLOW_BACKEND", "temporal")
    with pytest.raises(ValueError, match="required in production"):
        temporal_settings_from_environment()
    monkeypatch.setenv("ORQESTRA_TEMPORAL_TLS", "true")
    assert temporal_settings_from_environment().tls is True


# -- runtime bridge -------------------------------------------------------------


class _FakeHandle:
    def __init__(self, outcome, cancelled: list[str]) -> None:
        self._outcome = outcome
        self._cancelled = cancelled

    async def result(self):
        return self._outcome

    async def cancel(self) -> None:
        self._cancelled.append("cancelled")


class _FakeClient:
    def __init__(self) -> None:
        self.started: list[str] = []
        self.cancelled: list[str] = []

    async def start_workflow(self, fn, request, *, id, task_queue):
        self.started.append(id)
        from temporal_workflows import GovernedWorkflowOutcome

        outcome = GovernedWorkflowOutcome(
            workflow_id=request.workflow_id,
            steps=tuple(
                StepOutcome(
                    step_id=s.step_id, capability=s.capability, state="succeeded"
                )
                for s in request.steps
            ),
            terminal_status="completed",
        )
        return _FakeHandle(outcome, self.cancelled)

    def get_workflow_handle(self, workflow_id):
        return _FakeHandle(None, self.cancelled)


def test_temporal_runtime_bridges_sync_calls_over_event_loop_thread() -> None:
    fake = _FakeClient()

    async def factory():
        return fake

    runtime = TemporalRuntime(
        TemporalSettings(backend="temporal", address="x:7233", namespace="default"),
        client_factory=factory,
    )
    try:
        assert runtime.ready() is True
        step = ReadPlanStep("s1", "analytics.read", {})
        outcome = runtime.run_workflow(principal(), "task-9", [step])
        assert outcome.workflow_id == "task-9"
        assert fake.started == ["orqestra:org-1:task-9"]
        runtime.cancel("org-1", "task-9")
        assert fake.cancelled == ["cancelled"]
    finally:
        runtime.close()


def test_temporal_runtime_connection_failure_is_not_ready() -> None:
    async def factory():
        raise OSError("no temporal")

    runtime = TemporalRuntime(
        TemporalSettings(backend="shadow", address="x:7233", namespace="default"),
        client_factory=factory,
    )
    try:
        assert runtime.ready() is False
        with pytest.raises(TemporalRuntimeUnavailableError):
            runtime.run_workflow(
                principal(), "task-1", [ReadPlanStep("s1", "analytics.read", {})]
            )
    finally:
        runtime.close()


# -- governance submission settings --------------------------------------------


def test_governance_client_disabled_without_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from control_api.settings import governance_submission_client_from_environment

    monkeypatch.delenv("ORQESTRA_OPENMETADATA_ENDPOINT", raising=False)
    monkeypatch.delenv("ORQESTRA_OPENMETADATA_ENDPOINT_FILE", raising=False)
    assert governance_submission_client_from_environment() is None


def test_governance_client_built_with_defaults_and_token_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    from control_api.settings import governance_submission_client_from_environment

    token_file = tmp_path / "token.txt"
    token_file.write_text("secret-token\n", encoding="utf-8")
    monkeypatch.setenv("ORQESTRA_OPENMETADATA_ENDPOINT", "http://openmetadata:8585")
    monkeypatch.delenv("ORQESTRA_PRESIDIO_ANALYZER_ENDPOINT", raising=False)
    monkeypatch.delenv("ORQESTRA_PRESIDIO_ANONYMIZER_ENDPOINT", raising=False)
    monkeypatch.setenv("ORQESTRA_OPENMETADATA_API_TOKEN_FILE", str(token_file))
    monkeypatch.delenv("ORQESTRA_OPENMETADATA_API_TOKEN", raising=False)

    client = governance_submission_client_from_environment()
    assert client is not None
    assert client._api_token == "secret-token"  # noqa: SLF001 - composition check


# -- HTTP cancel route ---------------------------------------------------------


def test_http_cancel_route_delegates_tenant_scoped() -> None:
    import json as _json

    from control_api import GovernedReadControl
    from control_api.http import WsgiGovernedReadApplication

    class _Resolver:
        def resolve(self, environ):
            return principal()

    class _StubService:
        def run_goal(self, principal, goal, context):  # pragma: no cover
            raise AssertionError("not used")

        def report_for(self, principal, trace_id):
            return None

        def reports_for(self, principal, *, limit=20):
            return ()

    class _Context:
        def build(self, principal, goal):
            return GovernedContext("org-1", ())

    cancelled: list[tuple[str, str]] = []

    def canceller(p: Principal, trace_id: str) -> None:
        if trace_id == "missing":
            raise LookupError(trace_id)
        cancelled.append((p.org_id, trace_id))

    control = GovernedReadControl(
        _StubService(), _Context(), canceller=canceller  # type: ignore[arg-type]
    )
    app = WsgiGovernedReadApplication(control, _Resolver())

    def call(path: str):
        status: dict[str, str] = {}

        def start_response(s, headers):
            status["code"] = s

        body = b"".join(
            app(
                {
                    "REQUEST_METHOD": "POST",
                    "PATH_INFO": path,
                    "CONTENT_LENGTH": "0",
                    "wsgi.input": __import__("io").BytesIO(b""),
                },
                start_response,
            )
        )
        return status["code"], _json.loads(body)

    code, payload = call("/api/workflows/task-9/cancel")
    assert code.startswith("202")
    assert payload == {"status": "cancellation_requested", "trace_id": "task-9"}
    assert cancelled == [("org-1", "task-9")]

    code, _payload = call("/api/workflows/missing/cancel")
    assert code.startswith("404")


# -- activities persistence ------------------------------------------------------


def test_activity_persists_serialized_result_and_denied_mapping() -> None:
    from temporal_workflows import GovernedActivities, StepExecutionRequest, StepRequest

    store = _FakeIdempotencyStore()
    ledger = _FakeLedger()

    denying = GovernedActivities(
        executor=FakeExecutor(deny=True), idempotency=store, audit_sink=ledger
    )
    request = StepExecutionRequest(
        org_id="org-1",
        user_id="user-1",
        roles=("viewer",),
        workflow_id="task-1",
        step=StepRequest(step_id="s1", capability="analytics.read"),
    )
    outcome = denying.execute_step(request)
    assert outcome.state == "denied"
    record = store.get("org-1", "task-1:s1")
    assert record is not None
    assert record.response["state"] == "denied"

    allowing = GovernedActivities(
        executor=FakeExecutor(), idempotency=store, audit_sink=ledger
    )
    outcome = allowing.execute_step(
        StepExecutionRequest(
            org_id="org-1",
            user_id="user-1",
            roles=("viewer",),
            workflow_id="task-2",
            step=StepRequest(step_id="s1", capability="analytics.read"),
        )
    )
    assert outcome.state == "succeeded"
    record = store.get("org-1", "task-2:s1")
    assert record is not None
    assert record.response["value"] == {"rows": 1}
    assert record.response["evidence"][0]["reference"] == "table:revenue"
