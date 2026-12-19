"""Typed, catalog-derived read plans compiled to read-only SQL.

The plan is assembled only inside the trusted server boundary; identifiers are
validated against catalog metadata before they reach this module and are
re-validated here as plain SQL identifiers.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from execution_kernel import QueryPlan

_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
MAX_COLUMNS = 32
MAX_LIMIT = 1_000


class ReadPlanError(ValueError):
    """Raised when a typed read plan cannot be safely materialized."""


def _identifier(value: str, field_name: str) -> str:
    if not isinstance(value, str) or not _IDENTIFIER.match(value):
        raise ReadPlanError(f"{field_name} must be a plain SQL identifier")
    return value


@dataclass(frozen=True, slots=True)
class TypedReadPlan:
    """A bounded read over one catalogued tenant table."""

    source_id: str
    table: str
    columns: tuple[str, ...]
    limit: int = 100

    def __post_init__(self) -> None:
        if not isinstance(self.source_id, str) or not self.source_id.strip():
            raise ReadPlanError("source_id must be a non-empty string")
        object.__setattr__(self, "source_id", self.source_id.strip())
        object.__setattr__(self, "table", _identifier(self.table, "table"))
        columns = tuple(self.columns)
        if not columns:
            raise ReadPlanError("columns must not be empty")
        if len(columns) > MAX_COLUMNS:
            raise ReadPlanError(f"columns must not exceed {MAX_COLUMNS}")
        if len(set(columns)) != len(columns):
            raise ReadPlanError("columns must be unique")
        object.__setattr__(
            self,
            "columns",
            tuple(_identifier(column, "column") for column in columns),
        )
        if isinstance(self.limit, bool) or not isinstance(self.limit, int):
            raise ReadPlanError("limit must be an integer")
        if not 1 <= self.limit <= MAX_LIMIT:
            raise ReadPlanError(f"limit must be between 1 and {MAX_LIMIT}")


def compile_read_plan(plan: TypedReadPlan) -> QueryPlan:
    """Materialize a typed plan as a read-only query without caller SQL."""

    if not isinstance(plan, TypedReadPlan):
        raise ReadPlanError("plan must be a TypedReadPlan")
    columns = ", ".join(f'"{column}"' for column in plan.columns)
    return QueryPlan(
        sql=(
            f'SELECT {columns} FROM "{plan.table}" '
            f"LIMIT {plan.limit}"
        ),
        params={},
    )
