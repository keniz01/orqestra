"""Typed, credential-free contracts for asynchronous connector execution."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from execution_kernel import Principal

from .security import EgressPolicy, SecretReference


_CREDENTIAL_KEY = re.compile(
    r"(?:credential|password|passwd|secret|token|api[_-]?key|private[_-]?key)",
    re.IGNORECASE,
)
MAX_STATEMENT_LENGTH = 100_000
MAX_PARAMETER_DEPTH = 8
MAX_PARAMETER_ITEMS = 256
MAX_PARAMETER_TEXT_LENGTH = 16_384
MAX_RESULT_ROWS = 100_000
MAX_RESULT_BYTES = 50_000_000
MAX_EXECUTION_SECONDS = 300.0
MAX_IDENTIFIER_LENGTH = 256
MAX_TARGET_LENGTH = 4_096


def _text(value: str, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value.strip()


def _reject_credentials(
    value: Any, path: str = "parameters", *, depth: int = 0, items: list[int] | None = None
) -> None:
    if items is None:
        items = [0]
    if depth > MAX_PARAMETER_DEPTH:
        raise ValueError(f"{path} exceeds the maximum nesting depth")
    if isinstance(value, Mapping):
        for key, nested in value.items():
            items[0] += 1
            if items[0] > MAX_PARAMETER_ITEMS:
                raise ValueError("parameters exceed the maximum item count")
            if _CREDENTIAL_KEY.search(str(key)):
                raise ValueError(f"{path} contains credential-bearing field")
            _reject_credentials(nested, f"{path}.{key}", depth=depth + 1, items=items)
    elif isinstance(value, (tuple, list, set, frozenset)):
        for index, nested in enumerate(value):
            items[0] += 1
            if items[0] > MAX_PARAMETER_ITEMS:
                raise ValueError("parameters exceed the maximum item count")
            _reject_credentials(nested, f"{path}[{index}]", depth=depth + 1, items=items)
    elif isinstance(value, str) and len(value) > MAX_PARAMETER_TEXT_LENGTH:
        raise ValueError(f"{path} exceeds the maximum text length")


@dataclass(frozen=True, slots=True)
class ConnectorIdentity:
    """A server-owned connector identity; callers provide only a logical database."""

    org_id: str
    database_id: str
    connector_id: str

    def __post_init__(self) -> None:
        for name in ("org_id", "database_id", "connector_id"):
            value = _text(getattr(self, name), name)
            if len(value) > MAX_IDENTIFIER_LENGTH:
                raise ValueError(f"{name} exceeds the maximum length")
            object.__setattr__(self, name, value)


@dataclass(frozen=True, slots=True)
class ConnectorBinding:
    """Server-owned routing data used internally by a connector adapter."""

    identity: ConnectorIdentity
    target: str
    secret_ref: SecretReference
    egress_policy: EgressPolicy

    def __post_init__(self) -> None:
        target = _text(self.target, "target")
        if len(target) > MAX_TARGET_LENGTH:
            raise ValueError("target exceeds the maximum length")
        object.__setattr__(self, "target", target)


@dataclass(frozen=True, slots=True)
class ExecutionTimeout:
    """The maximum duration a connector invocation may run."""

    seconds: float

    def __post_init__(self) -> None:
        if self.seconds <= 0 or self.seconds > MAX_EXECUTION_SECONDS:
            raise ValueError(
                f"seconds must be greater than zero and at most {MAX_EXECUTION_SECONDS}"
            )


@dataclass(frozen=True, slots=True)
class ExecutionRequest:
    """A logical request with no connector routing or credential inputs."""

    principal: Principal
    database_id: str
    statement: str
    parameters: Mapping[str, Any] = field(default_factory=dict)
    max_rows: int = 5_000
    max_result_bytes: int = 5_000_000
    task_id: str | None = None
    requested_at: datetime | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "database_id", _text(self.database_id, "database_id"))
        object.__setattr__(self, "statement", _text(self.statement, "statement"))
        if len(self.statement) > MAX_STATEMENT_LENGTH:
            raise ValueError("statement exceeds the maximum length")
        if self.max_rows < 1 or self.max_result_bytes < 1:
            raise ValueError("result bounds must be positive")
        if self.max_rows > MAX_RESULT_ROWS or self.max_result_bytes > MAX_RESULT_BYTES:
            raise ValueError("result bounds exceed the server maximum")
        if self.task_id is not None:
            object.__setattr__(self, "task_id", _text(self.task_id, "task_id"))
        if not isinstance(self.parameters, Mapping):
            raise ValueError("parameters must be a mapping")
        _reject_credentials(self.parameters)
        object.__setattr__(self, "parameters", dict(self.parameters))


@dataclass(frozen=True, slots=True)
class BoundExecutionRequest:
    """Internal request after server-side tenant/database binding resolution."""

    request: ExecutionRequest
    binding: ConnectorBinding


@dataclass(frozen=True, slots=True)
class ExecutionResult:
    """A bounded connector result."""

    rows: tuple[Mapping[str, Any], ...]
    truncated: bool = False
    result_bytes: int = 0

    def __post_init__(self) -> None:
        if len(self.rows) > MAX_RESULT_ROWS:
            raise ValueError("rows exceed the server maximum")
        if self.result_bytes < 0 or self.result_bytes > MAX_RESULT_BYTES:
            raise ValueError("result_bytes exceed the server maximum")


class CancellationToken:
    """Thread-safe cooperative cancellation signal for connector work."""

    def __init__(self) -> None:
        self._event = asyncio.Event()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def cancel(self) -> None:
        self._event.set()

    def raise_if_cancelled(self) -> None:
        if self.cancelled:
            raise ConnectorCancelledError("Connector execution was cancelled.")

    async def wait(self) -> None:
        await self._event.wait()


class ConnectorCancelledError(asyncio.CancelledError):
    """Raised when a connector invocation is cancelled by its caller."""


class ConnectorTimeoutError(TimeoutError):
    """Raised when a connector invocation exceeds its execution timeout."""
