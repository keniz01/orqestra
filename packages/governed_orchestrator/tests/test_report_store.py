from __future__ import annotations

import os

import psycopg
import pytest

from governed_orchestrator import PostgresControlPlaneStore, PostgresWorkflowReportStore
from read_workflows import (
    CritiqueState,
    ReadWorkflowReport,
    WorkflowCritique,
    WorkflowResultState,
)


pytestmark = pytest.mark.live


def _dsn() -> str:
    value = os.environ.get("ORQESTRA_TEST_POSTGRES_DSN")
    if not value:
        pytest.skip("Docker PostgreSQL is not running for the live integration test.")
    return value


def test_postgres_report_store_is_tenant_scoped():
    dsn = _dsn()
    with psycopg.connect(dsn) as connection:
        connection.execute("TRUNCATE workflow_reports RESTART IDENTITY CASCADE")
    store = PostgresWorkflowReportStore(PostgresControlPlaneStore(dsn))
    report = ReadWorkflowReport(
        goal="Find revenue",
        state=WorkflowResultState.COMPLETED,
        values={"rows": [{"amount": 42}]},
        citations=("query:abc",),
        query_hashes=("abc",),
        confidence=0.9,
        trace_id="task-report-1",
        critique=WorkflowCritique(
            state=CritiqueState.ACCEPTED,
            reason="Evidence was sufficient.",
            confidence=0.9,
        ),
    )

    store.save("org-1", report)

    assert store.get("org-1", "task-report-1") == report
    assert store.list("org-1") == (report,)
    assert store.list("org-2") == ()
    assert store.get("org-2", "task-report-1") is None
