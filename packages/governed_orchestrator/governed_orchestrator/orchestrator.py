"""Retained governed-read outcome contracts after Temporal cutover.

Workflow execution, retries, cancellation, and recovery are owned by
Temporal (``temporal_workflows.GovernedReadWorkflow``); the custom
lease/checkpoint state machine that used to live here was deleted in
Wave 3 workstream E. What remains is the execution boundary protocol and
the outcome value returned to the control boundary.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from execution_kernel import Principal
from read_workflows import (
    GovernedCapabilityResult,
    ReadPlanStep,
    ReadWorkflowReport,
    ReadWorkflowResult,
)
from task_runtime import Task


class GovernedCapabilityExecutor(Protocol):
    """The sole execution boundary used by step execution."""

    def execute(
        self,
        principal: Principal,
        task_id: str,
        step: ReadPlanStep,
    ) -> GovernedCapabilityResult:
        """Invoke one already-governed capability without credentials."""


@dataclass(frozen=True, slots=True)
class GovernedReadOutcome:
    """The durable identifiers and result returned by a workflow run."""

    task: Task
    result: ReadWorkflowResult
    report: ReadWorkflowReport | None = None
