from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Mapping

import psycopg
import pytest

from approval_plane import PostgresApprovalRepository
from connector_execution import (
    AsyncConnectorRunner,
    ConnectorBinding,
    ConnectorBindingRegistry,
    ConnectorIdentity,
    EgressPolicy,
    SecretReference,
)
from execution_kernel import (
    AuditEvent,
    ExecutionKernel,
    Principal,
    TenantBinding,
    TenantBindingRegistry,
)
from tests.policy_fixtures import StaticPolicyEvaluator
from governance import GovernanceEvent
from governed_orchestrator import (
    PostgresControlPlaneStore,
    PostgresGovernanceLedger,
    PostgresTaskRepository,
)
from memory_service import PostgresMemoryStore
from read_workflows import ResultAssemblingReadWorkflowRunner
from semantic_catalog import PostgresSemanticCatalog


NOW = datetime(2030, 1, 1, 12, tzinfo=timezone.utc)


def _dsn() -> str:
    value = os.environ.get("ORQESTRA_TEST_POSTGRES_DSN")
    if not value:
        pytest.skip("Docker PostgreSQL is not running for the live integration test.")
    return value


class FixtureQueryExecutor:
    def execute(
        self,
        binding: TenantBinding,
        query: Any,
        params: Mapping[str, Any],
    ) -> tuple[Mapping[str, Any], ...]:
        assert binding.org_id == "org-1"
        assert binding.database_id == "analytics"
        return ({"id": "customer-1", "email": "customer@example.test"},)


@dataclass
class GovernanceHarness:
    actor: Principal
    approver: Principal
    other_tenant: Principal
    ledger: PostgresGovernanceLedger
    tasks: PostgresTaskRepository
    approvals: PostgresApprovalRepository
    kernel: ExecutionKernel
    connectors: AsyncConnectorRunner
    catalog: PostgresSemanticCatalog
    memory: PostgresMemoryStore
    read_workflows: ResultAssemblingReadWorkflowRunner


@pytest.fixture
def governance_harness() -> GovernanceHarness:
    dsn = _dsn()
    # Fresh tenant state per test (the pre-Phase-4 harness was in-memory).
    with psycopg.connect(dsn) as connection:
        connection.execute(
            "TRUNCATE approval_requests, control_tasks, temporal_step_results, "
            "workflow_reports, governance_events, catalog_embeddings, "
            "embedding_jobs, catalog_sources, semantic_facts, memory_records "
            "RESTART IDENTITY CASCADE"
        )
    store = PostgresControlPlaneStore(dsn)
    actor = Principal("analyst-1", "org-1", frozenset({"analyst"}))
    approver = Principal("approver-1", "org-1", frozenset({"approver"}))
    other_tenant = Principal("analyst-2", "org-2", frozenset({"analyst"}))
    ledger = PostgresGovernanceLedger(store)

    def record(event: GovernanceEvent) -> None:
        ledger.append(event)

    store.set_event_sink(record)
    tasks = PostgresTaskRepository(store)
    approvals = PostgresApprovalRepository(dsn, event_sink=record)

    def record_audit(event: AuditEvent) -> None:
        record(
            GovernanceEvent(
                org_id=event.org_id,
                event_type=f"kernel.{event.event_type}",
                actor_user_id=event.user_id,
                decision=event.decision,
                reason=event.reason,
                task_id=event.task_id,
                capability=event.capability,
                payload={"database_id": event.database_id, "query_hash": event.query_hash},
                occurred_at=event.occurred_at,
            )
        )

    kernel = ExecutionKernel(
        tenants=TenantBindingRegistry(
            {
                ("org-1", "analytics"): TenantBinding(
                    "org-1", "analytics", "warehouse-1", "server-owned-target"
                )
            }
        ),
        policy=StaticPolicyEvaluator(
            allow_rules=(
                {
                    "capability": "data.execute_read_query",
                    "org_id": "org-1",
                    "roles": ("analyst",),
                    "database_id": "analytics",
                    "tables": ("customers",),
                    "masked_columns": ("email",),
                },
            )
        ),
        executor=FixtureQueryExecutor(),
        audit_sink=record_audit,
    )
    connectors = AsyncConnectorRunner(
        ConnectorBindingRegistry(
            {
                ("org-1", "analytics"): ConnectorBinding(
                    ConnectorIdentity("org-1", "analytics", "warehouse-1"),
                    "server-owned-target",
                    SecretReference("connectors/org-1/analytics"),
                    EgressPolicy(frozenset({"server-owned-target"})),
                )
            }
        )
    )

    return GovernanceHarness(
        actor=actor,
        approver=approver,
        other_tenant=other_tenant,
        ledger=ledger,
        tasks=tasks,
        approvals=approvals,
        kernel=kernel,
        connectors=connectors,
        catalog=PostgresSemanticCatalog(dsn),
        memory=PostgresMemoryStore(dsn),
        read_workflows=ResultAssemblingReadWorkflowRunner(),
    )
