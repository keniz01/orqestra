"""Stable contracts shared by the governed execution kernel."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from threading import Event
from time import monotonic
from typing import Any, Mapping
from urllib.parse import urlsplit


def _required_text(value: str, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty string")
    return value.strip()


@dataclass(frozen=True, slots=True)
class Principal:
    """Trusted identity created only after an upstream authenticator validates it."""

    user_id: str
    org_id: str
    roles: frozenset[str] = frozenset()
    attributes: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "user_id", _required_text(self.user_id, "user_id"))
        object.__setattr__(self, "org_id", _required_text(self.org_id, "org_id"))
        normalized_roles = frozenset(
            _required_text(role, "role").lower() for role in self.roles
        )
        object.__setattr__(self, "roles", normalized_roles)
        object.__setattr__(self, "attributes", dict(self.attributes))


@dataclass(frozen=True, slots=True)
class DirectoryUser:
    """A tenant-owned identity provisioned through the identity directory."""

    org_id: str
    user_id: str
    user_name: str
    active: bool
    version: int
    created_at: datetime
    updated_at: datetime

    def __post_init__(self) -> None:
        for field_name in ("org_id", "user_id", "user_name"):
            object.__setattr__(
                self,
                field_name,
                _required_text(getattr(self, field_name), field_name),
            )
        if not isinstance(self.active, bool):
            raise ValueError("active must be a boolean")
        if self.version < 1:
            raise ValueError("version must be positive")
        for field_name in ("created_at", "updated_at"):
            value = getattr(self, field_name)
            if not isinstance(value, datetime) or value.tzinfo is None:
                raise ValueError(f"{field_name} must include timezone information")


@dataclass(frozen=True, slots=True)
class DirectoryGroup:
    """A tenant-owned group provisioned through the identity directory."""

    org_id: str
    group_id: str
    display_name: str
    active: bool
    version: int
    created_at: datetime
    updated_at: datetime
    member_user_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for field_name in ("org_id", "group_id", "display_name"):
            object.__setattr__(
                self,
                field_name,
                _required_text(getattr(self, field_name), field_name),
            )
        if not isinstance(self.active, bool):
            raise ValueError("active must be a boolean")
        if self.version < 1:
            raise ValueError("version must be positive")
        members = tuple(_required_text(member, "member_user_id") for member in self.member_user_ids)
        if len(set(members)) != len(members):
            raise ValueError("group members must be unique")
        object.__setattr__(self, "member_user_ids", members)
        for field_name in ("created_at", "updated_at"):
            value = getattr(self, field_name)
            if not isinstance(value, datetime) or value.tzinfo is None:
                raise ValueError(f"{field_name} must include timezone information")


class DirectoryConflict(ValueError):
    """Raised when directory provisioning conflicts with an existing identity."""


@dataclass(frozen=True, slots=True)
class TenantBinding:
    """Server-owned mapping from an organization/database pair to a data source."""

    org_id: str
    database_id: str
    connector_id: str
    target: str
    secret_ref: str | None = None
    allowed_hosts: frozenset[str] = frozenset()
    allowed_ports: frozenset[int] = frozenset()
    status: str = "active"
    configuration_version: int = 1
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def __post_init__(self) -> None:
        for field_name in ("org_id", "database_id", "connector_id", "target"):
            object.__setattr__(
                self,
                field_name,
                _required_text(getattr(self, field_name), field_name),
            )
        parsed = urlsplit(self.target)
        if parsed.username is not None or parsed.password is not None:
            raise ValueError("Tenant binding targets must not contain credentials.")
        if self.secret_ref is not None:
            object.__setattr__(
                self, "secret_ref", _required_text(self.secret_ref, "secret_ref")
            )
        if self.status not in {"provisioning", "active", "disabled", "retiring"}:
            raise ValueError("status is not a supported tenant binding state")
        if not isinstance(self.configuration_version, int) or self.configuration_version < 1:
            raise ValueError("configuration_version must be positive")
        for field_name in ("created_at", "updated_at"):
            value = getattr(self, field_name)
            if not isinstance(value, datetime) or value.tzinfo is None:
                raise ValueError(f"{field_name} must include timezone information")
        hosts = frozenset(
            _required_text(host, "allowed_host").lower()
            for host in self.allowed_hosts
        )
        ports = frozenset(self.allowed_ports)
        if any(not isinstance(port, int) or not 1 <= port <= 65535 for port in ports):
            raise ValueError("allowed ports must be between 1 and 65535")
        object.__setattr__(self, "allowed_hosts", hosts)
        object.__setattr__(self, "allowed_ports", ports)
        if hosts:
            if parsed.hostname is None or parsed.hostname.lower() not in hosts:
                raise ValueError("Tenant binding target is outside its egress policy.")
            try:
                port = parsed.port
            except ValueError as exc:
                raise ValueError("Tenant binding target has an invalid port.") from exc
            if ports and port not in ports:
                raise ValueError("Tenant binding target port is outside its egress policy.")

    def allows_target(self) -> bool:
        """Return whether this server-owned target remains within its egress policy."""

        parsed = urlsplit(self.target)
        if parsed.username is not None or parsed.password is not None:
            return False
        if not self.allowed_hosts:
            return True
        if parsed.hostname is None or parsed.hostname.lower() not in self.allowed_hosts:
            return False
        try:
            port = parsed.port
        except ValueError:
            return False
        return not self.allowed_ports or port in self.allowed_ports


@dataclass(frozen=True, slots=True)
class DelegationContext:
    """Bounded authority granted to an agent for one task."""

    agent_id: str
    task_id: str
    allowed_capabilities: frozenset[str]
    expires_at: datetime
    approval_id: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "agent_id", _required_text(self.agent_id, "agent_id"))
        object.__setattr__(self, "task_id", _required_text(self.task_id, "task_id"))
        capabilities = frozenset(
            _required_text(capability, "capability")
            for capability in self.allowed_capabilities
        )
        if not capabilities:
            raise ValueError("allowed_capabilities must not be empty")
        object.__setattr__(self, "allowed_capabilities", capabilities)
        if self.expires_at.tzinfo is None:
            raise ValueError("expires_at must include timezone information")
        if self.approval_id is not None:
            object.__setattr__(
                self, "approval_id", _required_text(self.approval_id, "approval_id")
            )

    def allows(self, capability: str, now: datetime | None = None) -> bool:
        """Return whether this delegation can invoke a capability right now."""

        current_time = now or datetime.now(timezone.utc)
        return (
            capability in self.allowed_capabilities
            and current_time < self.expires_at
        )


@dataclass(frozen=True, slots=True)
class CapabilityRequest:
    """A typed request for one governed capability invocation."""

    principal: Principal
    capability: str
    database_id: str
    connector_id: str
    action: str = "read"
    tables: tuple[str, ...] = ()
    columns: frozenset[str] = frozenset()
    purpose: str = "analytical_read"
    task_id: str | None = None
    delegation: DelegationContext | None = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "capability", _required_text(self.capability, "capability")
        )
        object.__setattr__(
            self, "database_id", _required_text(self.database_id, "database_id")
        )
        object.__setattr__(
            self, "connector_id", _required_text(self.connector_id, "connector_id")
        )
        object.__setattr__(
            self, "action", _required_text(self.action, "action").lower()
        )
        object.__setattr__(
            self,
            "tables",
            tuple(_required_text(table, "table").lower() for table in self.tables),
        )
        object.__setattr__(
            self,
            "columns",
            frozenset(_required_text(column, "column").lower() for column in self.columns),
        )
        object.__setattr__(self, "purpose", _required_text(self.purpose, "purpose"))


@dataclass(frozen=True, slots=True)
class QueryPlan:
    """Model-independent, read-only query plan submitted to the kernel."""

    sql: str
    params: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.sql, str) or not self.sql.strip():
            raise ValueError("sql must be a non-empty string")
        object.__setattr__(self, "params", dict(self.params))


class ExecutionCancelled(RuntimeError):
    """Raised when a caller cancels an in-flight governed execution."""


class ExecutionTimedOut(TimeoutError):
    """Raised when a governed execution exceeds its configured deadline."""


class CancellationToken:
    """Thread-safe cancellation signal shared with cancellable executors."""

    def __init__(self) -> None:
        self._event = Event()

    def cancel(self) -> None:
        self._event.set()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()


@dataclass(slots=True)
class ExecutionContext:
    """Execution deadline and cancellation state exposed to connector adapters."""

    cancellation: CancellationToken
    timeout_seconds: float | None
    started_at: float = field(default_factory=monotonic)

    def ensure_active(self) -> None:
        if self.cancellation.cancelled:
            raise ExecutionCancelled("Execution was cancelled.")
        if (
            self.timeout_seconds is not None
            and monotonic() - self.started_at >= self.timeout_seconds
        ):
            raise ExecutionTimedOut("Execution exceeded its timeout.")


@dataclass(frozen=True, slots=True)
class QueryResult:
    """Bounded result returned by a governed execution."""

    rows: tuple[Mapping[str, Any], ...]
    truncated: bool = False
    result_bytes: int = 0


@dataclass(frozen=True, slots=True)
class AuditEvent:
    """Append-only event emitted for every kernel decision and execution."""

    event_type: str
    user_id: str
    org_id: str
    capability: str
    database_id: str
    decision: str
    reason: str
    query_hash: str | None = None
    task_id: str | None = None
    agent_id: str | None = None
    occurred_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    payload: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for field_name in (
            "event_type",
            "user_id",
            "org_id",
            "capability",
            "database_id",
            "decision",
            "reason",
        ):
            object.__setattr__(
                self,
                field_name,
                _required_text(getattr(self, field_name), field_name),
            )
        object.__setattr__(self, "payload", dict(self.payload))
