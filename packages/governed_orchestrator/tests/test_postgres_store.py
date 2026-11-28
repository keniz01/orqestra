from __future__ import annotations

import os
from datetime import timedelta

import pytest

from execution_kernel import Principal
from governed_orchestrator import (
    PostgresCheckpointStore,
    PostgresControlPlaneStore,
    PostgresLeaseStore,
    PostgresTaskRepository,
    PostgresWorkflowReportStore,
)
from read_workflows import ReadWorkflowReport, WorkflowResultState
from task_runtime import PlanStep, TaskScopeError, TaskStatus


pytestmark = pytest.mark.live


def _dsn() -> str:
    value = os.environ.get("ORQESTRA_TEST_POSTGRES_DSN")
    if not value:
        pytest.skip("Docker PostgreSQL is not running for the live integration test.")
    return value


def test_postgres_control_plane_survives_reopen_and_preserves_tenant_scope():
    dsn = _dsn()
    principal = Principal("user-1", "org-1", frozenset({"viewer"}))
    other_principal = Principal("user-2", "org-2", frozenset({"viewer"}))
    store = PostgresControlPlaneStore(dsn)
    tasks = PostgresTaskRepository(store)
    task = tasks.create(principal, "read revenue", [PlanStep("read", "catalog.metric")])
    task = tasks.transition(
        principal,
        task.task_id,
        TaskStatus.RUNNING,
        expected_version=task.version,
    )
    lease = PostgresLeaseStore(store).acquire(
        task.task_id,
        "worker-1",
        timedelta(minutes=1),
    )
    checkpoint = PostgresCheckpointStore(store).save(
        task.task_id,
        {"status": "running"},
    )
    PostgresWorkflowReportStore(store).save(
        principal.org_id,
        ReadWorkflowReport(
            "read revenue",
            WorkflowResultState.PARTIAL,
            {},
            (),
            (),
            None,
            task.task_id,
        ),
    )

    reopened = PostgresControlPlaneStore(dsn)
    assert PostgresTaskRepository(reopened).get(principal, task.task_id).status is TaskStatus.RUNNING
    assert PostgresCheckpointStore(reopened).latest(task.task_id).version == checkpoint.version
    assert PostgresLeaseStore(reopened).get(task.task_id).lease_id == lease.lease_id
    assert (
        PostgresWorkflowReportStore(reopened)
        .get(principal.org_id, task.task_id)
        .trace_id
        == task.task_id
    )
    with pytest.raises(TaskScopeError):
        PostgresTaskRepository(reopened).get(other_principal, task.task_id)
