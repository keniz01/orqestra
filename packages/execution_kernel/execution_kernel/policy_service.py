"""Bounded policy-service contracts and fail-closed policy adapter."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from .contracts import CapabilityRequest
from .policy import DecisionProvenance


@dataclass(frozen=True, slots=True)
class PolicyDecisionRequest:
    """The bounded, tenant-scoped input sent to a policy service."""

    user_id: str
    tenant_id: str
    roles: frozenset[str]
    capability: str
    database_id: str
    connector_id: str
    action: str = "read"
    tables: tuple[str, ...] = ()
    columns: frozenset[str] = frozenset()
    purpose: str = "analytical_read"
    task_id: str | None = None

    def __post_init__(self) -> None:
        for field_name in (
            "user_id",
            "tenant_id",
            "capability",
            "database_id",
            "connector_id",
            "action",
            "purpose",
        ):
            value = getattr(self, field_name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{field_name} must be a non-empty string")
            object.__setattr__(self, field_name, value.strip())
        object.__setattr__(self, "action", self.action.lower())
        object.__setattr__(self, "roles", _normalized_strings(self.roles, "roles"))
        object.__setattr__(self, "tables", tuple(_normalized_strings(self.tables, "tables")))
        object.__setattr__(
            self, "columns", _normalized_strings(self.columns, "columns")
        )
        if self.task_id is not None and (
            not isinstance(self.task_id, str) or not self.task_id.strip()
        ):
            raise ValueError("task_id must be a non-empty string when provided")

    @classmethod
    def from_capability_request(cls, request: CapabilityRequest) -> PolicyDecisionRequest:
        return cls(
            user_id=request.principal.user_id,
            tenant_id=request.principal.org_id,
            roles=request.principal.roles,
            capability=request.capability,
            database_id=request.database_id,
            connector_id=request.connector_id,
            action=request.action,
            tables=request.tables,
            columns=request.columns,
            purpose=request.purpose,
            task_id=request.task_id,
        )


@dataclass(frozen=True, slots=True)
class PolicyDecisionResponse:
    """Typed response required from a policy service."""

    allowed: bool
    reason: str
    provenance: DecisionProvenance
    masked_columns: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        if type(self.allowed) is not bool:
            raise ValueError("allowed must be a boolean")
        if not isinstance(self.reason, str) or not self.reason.strip():
            raise ValueError("reason must be a non-empty string")
        object.__setattr__(self, "reason", self.reason.strip())
        object.__setattr__(
            self,
            "masked_columns",
            _normalized_strings(self.masked_columns, "masked_columns"),
        )


class PolicyService(Protocol):
    """Remote or local policy decision point boundary."""

    def decide(self, request: PolicyDecisionRequest) -> object:
        ...

def _normalized_strings(values: object, field_name: str) -> frozenset[str]:
    if isinstance(values, (str, bytes)) or not isinstance(values, (tuple, list, set, frozenset)):
        raise ValueError(f"{field_name} must be a collection of strings")
    normalized: set[str] = set()
    for value in values:
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{field_name} must contain non-empty strings")
        normalized.add(value.strip().lower())
    return frozenset(normalized)
