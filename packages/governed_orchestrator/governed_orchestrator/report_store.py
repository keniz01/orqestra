"""Tenant-scoped durable storage for evidence-backed workflow reports."""

from __future__ import annotations

from typing import Protocol

from read_workflows import (
    ReadWorkflowReport,
)


class WorkflowReportStore(Protocol):
    def save(self, org_id: str, report: ReadWorkflowReport) -> None:
        ...

    def get(self, org_id: str, trace_id: str) -> ReadWorkflowReport | None:
        ...

    def list(
        self, org_id: str, *, limit: int = 20
    ) -> tuple[ReadWorkflowReport, ...]:
        ...
