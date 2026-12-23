"""Expert SQL as a capability-backed mode over the execution kernel.

The browser never receives database credentials and never reaches a connector
directly: every statement is validated, policy-evaluated, executed in a
read-only transaction, bounded, and audited by the same kernel used by the
typed read workflow and the MCP surface.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from execution_kernel import ExecutionKernel, Principal, QueryPlan


@dataclass(frozen=True, slots=True)
class ExpertQueryRequest:
    """A validated-shape expert SQL request; the kernel still validates the SQL."""

    database_id: str
    sql: str
    params: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.database_id, str) or not self.database_id.strip():
            raise ValueError("database_id must be a non-empty string")
        if not isinstance(self.sql, str) or not self.sql.strip():
            raise ValueError("sql must be a non-empty string")
        if not isinstance(self.params, Mapping):
            raise ValueError("params must be an object")
        object.__setattr__(self, "database_id", self.database_id.strip())
        object.__setattr__(self, "params", dict(self.params))


@dataclass(frozen=True, slots=True)
class ExpertQueryResponse:
    """Bounded, tenant-scoped result of one governed expert query."""

    database_id: str
    query_hash: str
    rows: tuple[Mapping[str, Any], ...]
    truncated: bool
    result_bytes: int


class ExpertQueryControl:
    """Expose raw SQL only through the governed capability boundary."""

    def __init__(
        self,
        kernel: ExecutionKernel,
        *,
        max_sql_chars: int = 10_000,
        max_params: int = 100,
    ) -> None:
        if max_sql_chars < 1 or max_params < 1:
            raise ValueError("expert query limits must be positive")
        self._kernel = kernel
        self._max_sql_chars = max_sql_chars
        self._max_params = max_params

    def execute(
        self, principal: Principal, request: ExpertQueryRequest
    ) -> ExpertQueryResponse:
        if len(request.sql) > self._max_sql_chars:
            raise ValueError("sql exceeds the maximum length")
        if len(request.params) > self._max_params:
            raise ValueError("params exceed the maximum count")
        plan = QueryPlan(sql=request.sql, params=request.params)
        result = self._kernel.execute(
            principal=principal,
            database_id=request.database_id,
            plan=plan,
        )
        return ExpertQueryResponse(
            database_id=request.database_id,
            query_hash=hashlib.sha256(
                request.sql.strip().encode("utf-8")
            ).hexdigest(),
            rows=tuple(result.rows),
            truncated=result.truncated,
            result_bytes=result.result_bytes,
        )
