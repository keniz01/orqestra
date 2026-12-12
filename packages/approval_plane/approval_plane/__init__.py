"""Tenant-scoped approval contracts and PostgreSQL repository."""

from .models import ApprovalDecision, ApprovalRequest, ApprovalStatus
from .postgres_store import PostgresApprovalRepository
from .store import (
    ApprovalConflict,
    ApprovalRepository,
    ApprovalNotFound,
    ApprovalScopeError,
    InvalidApprovalDecision,
)

__all__ = [
    "ApprovalConflict",
    "ApprovalDecision",
    "ApprovalNotFound",
    "ApprovalRequest",
    "ApprovalRepository",
    "ApprovalScopeError",
    "ApprovalStatus",
    "InvalidApprovalDecision",
    "PostgresApprovalRepository",
]
