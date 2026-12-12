"""Tenant-scoped task state storage with optimistic concurrency."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Protocol, runtime_checkable

from execution_kernel import Principal

from .models import PlanStep, Task, TaskStatus


class TaskNotFound(LookupError):
    """Raised when a task does not exist."""


class TaskScopeError(PermissionError):
    """Raised when a principal accesses another tenant's task."""


class TaskConflict(RuntimeError):
    """Raised when a task version is stale."""


class InvalidTaskTransition(ValueError):
    """Raised when a task state transition is not permitted."""


@runtime_checkable
class TaskRepository(Protocol):
    """Persistence boundary for tenant-scoped task state."""

    def create(
        self,
        principal: Principal,
        goal: str,
        steps: Iterable[PlanStep],
    ) -> Task:
        ...

    def get(self, principal: Principal, task_id: str) -> Task:
        ...

    def transition(
        self,
        principal: Principal,
        task_id: str,
        target: TaskStatus,
        *,
        expected_version: int,
    ) -> Task:
        ...



# Explicit adapter name for callers that depend on the repository contract.
