"""Typed, catalog-derived read plans compiled to read-only SQL.

The plan is assembled only inside the trusted server boundary; identifiers are
validated against catalog metadata before they reach this module and are
re-validated here as plain SQL identifiers.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from execution_kernel import QueryPlan

_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
MAX_COLUMNS = 32
MAX_LIMIT = 1_000
_OPERATORS = frozenset({"=", "!=", "<", "<=", ">", ">=", "LIKE", "IN", "IS NULL", "IS NOT NULL"})


class ReadPlanError(ValueError):
    """Raised when a typed read plan cannot be safely materialized."""


def _identifier(value: str, field_name: str) -> str:
    if not isinstance(value, str) or not _IDENTIFIER.match(value):
        raise ReadPlanError(f"{field_name} must be a plain SQL identifier")
    return value


def _value(value: Any, field_name: str = "value") -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, (list, tuple)) and all(
        item is None or isinstance(item, (str, int, float, bool)) for item in value
    ):
        return tuple(value)
    raise ReadPlanError(f"{field_name} must be a scalar or scalar sequence")


@dataclass(frozen=True, slots=True)
class TypedPredicate:
    column: str
    operator: str
    value: Any = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "column", _identifier(self.column, "predicate column"))
        if self.operator not in _OPERATORS:
            raise ReadPlanError("predicate operator is not allowed")
        if self.operator in {"IS NULL", "IS NOT NULL"} and self.value is not None:
            raise ReadPlanError("null predicates do not accept a value")
        if self.operator == "IN":
            value = _value(self.value)
            if not isinstance(value, tuple) or not value:
                raise ReadPlanError("IN predicates require a non-empty value sequence")
            object.__setattr__(self, "value", value)
        elif self.operator not in {"IS NULL", "IS NOT NULL"}:
            object.__setattr__(self, "value", _value(self.value))


@dataclass(frozen=True, slots=True)
class TypedJoin:
    table: str
    left_column: str
    right_column: str
    join_type: str = "JOIN"

    def __post_init__(self) -> None:
        object.__setattr__(self, "table", _identifier(self.table, "join table"))
        object.__setattr__(self, "left_column", _identifier(self.left_column, "join left column"))
        object.__setattr__(self, "right_column", _identifier(self.right_column, "join right column"))
        if self.join_type not in {"JOIN", "INNER JOIN", "LEFT JOIN"}:
            raise ReadPlanError("join type is not allowed")


@dataclass(frozen=True, slots=True)
class TypedProjection:
    table: str
    column: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "table", _identifier(self.table, "projection table"))
        object.__setattr__(self, "column", _identifier(self.column, "projection column"))


@dataclass(frozen=True, slots=True)
class TypedReadPlan:
    """A bounded read over one catalogued tenant table."""

    source_id: str
    table: str
    columns: tuple[str, ...]
    predicates: tuple[TypedPredicate, ...] = ()
    joins: tuple[TypedJoin, ...] = ()
    projections: tuple[TypedProjection, ...] = ()
    distinct: bool = False
    limit: int = 100

    def __post_init__(self) -> None:
        if not isinstance(self.source_id, str) or not self.source_id.strip():
            raise ReadPlanError("source_id must be a non-empty string")
        object.__setattr__(self, "source_id", self.source_id.strip())
        object.__setattr__(self, "table", _identifier(self.table, "table"))
        if not all(isinstance(item, TypedPredicate) for item in self.predicates):
            raise ReadPlanError("predicates must be typed predicates")
        if not all(isinstance(item, TypedJoin) for item in self.joins):
            raise ReadPlanError("joins must be typed joins")
        if not all(isinstance(item, TypedProjection) for item in self.projections):
            raise ReadPlanError("projections must be typed projections")
        if not isinstance(self.distinct, bool):
            raise ReadPlanError("distinct must be a boolean")
        if len({join.table for join in self.joins}) != len(self.joins):
            raise ReadPlanError("join tables must be unique")
        if not isinstance(self.columns, (list, tuple)):
            raise ReadPlanError("columns must be a sequence of identifiers")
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
    qualifier = f'"{plan.table}".' if plan.joins else ""
    columns = [f'{qualifier}"{column}"' for column in plan.columns]
    columns.extend(f'"{item.table}"."{item.column}"' for item in plan.projections)
    if not columns:
        raise ReadPlanError("plan must project at least one column")
    params: dict[str, Any] = {}
    clauses: list[str] = []
    for join in plan.joins:
        clauses.append(
            f'{join.join_type} "{join.table}" ON "{plan.table}"."{join.left_column}" = '
            f'"{join.table}"."{join.right_column}"'
        )
    for index, predicate in enumerate(plan.predicates):
        column = f'{qualifier}"{predicate.column}"'
        if predicate.operator in {"IS NULL", "IS NOT NULL"}:
            clauses.append(f"{column} {predicate.operator}")
        elif predicate.operator == "IN":
            names = []
            for item_index, value in enumerate(predicate.value):
                name = f"p{index}_{item_index}"
                params[name] = value
                names.append(f"%({name})s")
            clauses.append(f"{column} IN ({', '.join(names)})")
        else:
            name = f"p{index}"
            params[name] = predicate.value
            clauses.append(f"{column} {predicate.operator} %({name})s")
    predicate_clauses = clauses[len(plan.joins):]
    where = f' WHERE {" AND ".join(predicate_clauses)}' if predicate_clauses else ""
    joins = " " + " ".join(clauses[: len(plan.joins)]) if plan.joins else ""
    return QueryPlan(
        sql=(
            f'SELECT {"DISTINCT " if plan.distinct else ""}{", ".join(columns)} '
            f'FROM "{plan.table}"{joins}{where} '
            f"LIMIT {plan.limit}"
        ),
        params=params,
    )
