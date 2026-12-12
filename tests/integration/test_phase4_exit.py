from __future__ import annotations

from tests.policy_fixtures import StaticPolicyEvaluator
from control_api import GovernedReadControl, GoalRequest
from control_api.temporal_service import WorkflowBackendService
from execution_kernel import (
    ExecutionKernel,
    Principal,
    QueryPlan,
    TenantBinding,
    TenantBindingRegistry,
)
import os

import psycopg
import pytest

from governed_orchestrator import (
    PostgresControlPlaneStore,
    PostgresGovernanceLedger,
    PostgresTaskRepository,
    PostgresWorkflowReportStore,
)
from read_workflows import (
    DeterministicReadWorkflowPlanner,
    GovernedContext,
    KernelCapabilityExecutor,
    KernelReadRequest,
    serialize_governed_capability_result,
)
from semantic_catalog import DataSourceMetadata, SourceKind
from temporal_workflows import (
    GovernedWorkflowOutcome,
    IdempotencyRecord,
    StepOutcome,
)


pytestmark = pytest.mark.live


class Connector:
    def execute(self, binding, query, params):
        return [{"amount": 42}]


class ServerOwnedQueryBuilder:
    def build(self, principal, step):
        return KernelReadRequest(
            database_id="analytics",
            plan=QueryPlan("SELECT amount FROM revenue"),
        )


class ContextProvider:
    def build(self, principal, goal):
        return GovernedContext(
            tenant_id=principal.org_id,
            catalog=(
                DataSourceMetadata(
                    tenant_id=principal.org_id,
                    source_id="warehouse",
                    name="Analytics warehouse",
                    kind=SourceKind.WAREHOUSE,
                ),
            ),
        )


class _StepResults:
    def __init__(self) -> None:
        self.records: dict[tuple[str, str], IdempotencyRecord] = {}

    def put(self, org_id: str, workflow_id: str, result) -> None:
        key = f"{workflow_id}:{result.step_id}"
        self.records[(org_id, key)] = IdempotencyRecord(
            key=key,
            request_hash="request-hash",
            response=serialize_governed_capability_result(result),
        )

    def get(self, org_id: str, key: str) -> IdempotencyRecord | None:
        return self.records.get((org_id, key))


class _WorkerRuntime:
    """Stand-in for the compiled worker: executes via the same kernel
    boundary and persists step results exactly as GovernedActivities does."""

    def __init__(self, executor, step_results: _StepResults) -> None:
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
        return GovernedWorkflowOutcome(
            workflow_id=workflow_id,
            steps=tuple(outcomes),
            terminal_status="completed",
        )

    def cancel(self, org_id: str, workflow_id: str) -> None:  # pragma: no cover
        raise AssertionError("cancel not used in this test")


def test_phase4_read_workflow_completes_with_governance_and_replay():
    principal = Principal(
        user_id="user-1",
        org_id="org-1",
        roles=frozenset({"viewer"}),
    )
    kernel = ExecutionKernel(
        tenants=TenantBindingRegistry(
            {
                ("org-1", "analytics"): TenantBinding(
                    "org-1",
                    "analytics",
                    "warehouse",
                    "server-owned",
                )
            }
        ),
        policy=StaticPolicyEvaluator(
            allow_rules=(
                {
                    "capability": "data.execute_read_query",
                    "org_id": "org-1",
                    "roles": ("viewer",),
                    "database_id": "analytics",
                    "tables": ("revenue",),
                },
            )
        ),
        executor=Connector(),
        audit_sink=lambda event: None,
    )
    capability_executor = KernelCapabilityExecutor(
        kernel,
        {
            "catalog.search_semantic_metadata": ServerOwnedQueryBuilder(),
            "data.plan_read_query": ServerOwnedQueryBuilder(),
        },
    )
    dsn = os.environ.get("ORQESTRA_TEST_POSTGRES_DSN")
    if not dsn:
        pytest.skip("Docker PostgreSQL is not running for the live integration test.")
    with psycopg.connect(dsn) as connection:
        connection.execute(
            "TRUNCATE control_tasks, workflow_reports, governance_events, "
            "temporal_step_results RESTART IDENTITY CASCADE"
        )
    store = PostgresControlPlaneStore(dsn)
    report_store = PostgresWorkflowReportStore(store)
    step_results = _StepResults()
    service = WorkflowBackendService(
        backend="temporal",
        planner=DeterministicReadWorkflowPlanner(),
        runtime=_WorkerRuntime(capability_executor, step_results),  # type: ignore[arg-type]
        tasks=PostgresTaskRepository(store),
        reports=report_store,
        step_results=step_results,
        ledger=PostgresGovernanceLedger(store),
        executor=capability_executor,
    )
    control = GovernedReadControl(service, ContextProvider())

    response = control.submit(principal, GoalRequest("compare monthly revenue"))
    outcome = service.report_for(principal, response.trace_id)

    assert outcome is not None
    assert outcome.state.value == "completed"
    assert outcome.trace_id == response.trace_id
    assert outcome.query_hashes
    assert control.report_for(principal, response.trace_id) == outcome
