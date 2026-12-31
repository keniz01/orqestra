"""Catalog-driven capability adapters for governed read workflows.

Both adapters read only through the tenant-scoped catalog boundary: the
semantic catalog applies the caller's organization predicate, row-level
security, and the catalog policy before any metadata is returned.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from typing import Protocol

from execution_kernel import Principal
from semantic_catalog import (
    CatalogPolicy,
    ColumnMetadata,
    DataSourceMetadata,
    TableMetadata,
)

from .context import CatalogReader, ContextScopeError
from .contracts import (
    CapabilityResultState,
    Evidence,
    GovernedCapabilityResult,
    ReadPlanStep,
)
from .execution import KernelReadRequest
from .read_plan import (
    ReadPlanError,
    TypedJoin,
    TypedPredicate,
    TypedProjection,
    TypedReadPlan,
    compile_read_plan,
)

_TOKEN = re.compile(r"[a-z0-9]+")


def _tokens(text: str) -> frozenset[str]:
    return frozenset(_TOKEN.findall(text.lower()))


def _overlap(text: str, goal_tokens: frozenset[str]) -> int:
    if not goal_tokens:
        return 0
    return len(_tokens(text) & goal_tokens)


def _goal_tokens(step: ReadPlanStep) -> frozenset[str]:
    goal = step.arguments.get("goal")
    return _tokens(goal) if isinstance(goal, str) else frozenset()


def _requested_source_ids(step: ReadPlanStep) -> frozenset[str] | None:
    requested = step.arguments.get("source_ids")
    if requested is None:
        return None
    if not isinstance(requested, (list, tuple)) or not all(
        isinstance(item, str) and item.strip() for item in requested
    ):
        raise PermissionError("source_ids must be catalog source identifiers.")
    return frozenset(item.strip() for item in requested)


def _authorized_sources(
    catalog: CatalogReader, principal: Principal
) -> tuple[DataSourceMetadata, ...]:
    sources = catalog.read(principal, CatalogPolicy())
    if any(source.tenant_id != principal.org_id for source in sources):
        raise ContextScopeError("catalog context crossed the tenant boundary")
    return tuple(sorted(sources, key=lambda source: source.source_id))


def _table_score(table: TableMetadata, goal_tokens: frozenset[str]) -> int:
    score = _overlap(table.name.replace("_", " "), goal_tokens) * 2
    score += _overlap(table.description, goal_tokens)
    score += sum(
        _overlap(column.name.replace("_", " "), goal_tokens)
        for column in table.columns
    )
    return score


def _column_score(column: ColumnMetadata, goal_tokens: frozenset[str]) -> int:
    return _overlap(column.name.replace("_", " "), goal_tokens) + _overlap(
        column.description, goal_tokens
    )


class CapabilityAdapter(Protocol):
    """Server-owned executor for one typed capability."""

    def execute(
        self, principal: Principal, task_id: str, step: ReadPlanStep
    ) -> GovernedCapabilityResult:
        """Run one already-planned step through its governed boundary."""


class SourceDatabaseResolver:
    """Resolve a catalog source to a server-owned logical database.

    A source resolves directly when its ID names one of the tenant's bound
    databases. A tenant with exactly one database keeps working with any
    catalog source ID; a tenant with several databases must align source IDs
    with logical database IDs rather than guess.
    """

    def __init__(
        self, databases: Mapping[str, Iterable[str]] | Callable[[str], Iterable[str]]
    ) -> None:
        self._database_source: Callable[[str], Iterable[str]] | None = None
        self._databases: dict[str, frozenset[str]] | None = None
        if callable(databases):
            self._database_source = databases
            return
        normalized: dict[str, frozenset[str]] = {}
        for org_id, values in databases.items():
            names = frozenset(
                value.strip()
                for value in values
                if isinstance(value, str) and value.strip()
            )
            if not isinstance(org_id, str) or not org_id.strip() or not names:
                raise ValueError("database bindings require tenants and databases")
            normalized[org_id.strip()] = names
        self._databases = normalized

    def resolve(self, org_id: str, source_id: str) -> str:
        if self._database_source is not None:
            bound = frozenset(self._database_source(org_id))
        else:
            assert self._databases is not None
            bound = self._databases.get(org_id) or frozenset()
        if not bound:
            raise PermissionError("Tenant has no database binding.")
        if source_id in bound:
            return source_id
        if len(bound) == 1:
            return next(iter(bound))
        raise PermissionError(
            "Catalog source is not bound to a database for this tenant."
        )


class CatalogReadPlanBuilder:
    """Build one bounded tenant read from policy-filtered catalog context."""

    def __init__(
        self,
        catalog: CatalogReader,
        database_for_source: Callable[[str, str], str],
        *,
        max_columns: int = 8,
        limit: int = 100,
    ) -> None:
        if not callable(database_for_source):
            raise ValueError("database_for_source must be callable")
        if max_columns < 1:
            raise ValueError("max_columns must be positive")
        if limit < 1:
            raise ValueError("limit must be positive")
        self._catalog = catalog
        self._database_for_source = database_for_source
        self._max_columns = max_columns
        self._limit = limit

    def build(self, principal: Principal, step: ReadPlanStep) -> KernelReadRequest:
        sources = _authorized_sources(self._catalog, principal)
        requested = _requested_source_ids(step)
        if requested is not None:
            sources = tuple(
                source for source in sources if source.source_id in requested
            )
        if not sources:
            raise PermissionError(
                "No catalog metadata is available for this tenant."
            )
        if "sql" in step.arguments:
            raise PermissionError("raw SQL is not accepted in read plan arguments")
        goal_tokens = _goal_tokens(step)
        requested_table = step.arguments.get("table")
        if requested_table is not None and not isinstance(requested_table, str):
            raise PermissionError("table must be a catalog table name")
        candidates = tuple(
            (source, table)
            for source in sources
            for table in source.tables
            if table.columns
            and (requested_table is None or requested_table in {table.name, table.table_id})
        )
        source, table = min(
            (
                item for item in candidates
            ),
            key=lambda item: (
                -_table_score(item[1], goal_tokens),
                item[0].source_id,
                item[1].name,
            ),
            default=(None, None),
        )
        if source is None or table is None:
            raise PermissionError(
                "Catalog metadata has no readable table for this tenant."
            )
        columns_argument = step.arguments.get("columns")
        if columns_argument is not None:
            if (
                not isinstance(columns_argument, (list, tuple))
                or not columns_argument
                or not all(isinstance(column, str) for column in columns_argument)
            ):
                raise PermissionError("columns must be a non-empty catalog column list")
            columns = tuple(columns_argument)
        else:
            columns = tuple(
                column.name
                for _index, column in sorted(
                    enumerate(table.columns),
                    key=lambda item: (-_column_score(item[1], goal_tokens), item[0]),
                )[: self._max_columns]
            )
        known_columns = {column.name for column in table.columns}
        if any(column not in known_columns for column in columns):
            raise PermissionError("read columns must be present in the catalog")
        predicates = self._predicates(step.arguments.get("predicates"), known_columns)
        joins = self._joins(step.arguments.get("joins"), source, table, sources)
        projections = self._projections(
            step.arguments.get("projections"), joins, source, sources
        )
        distinct = step.arguments.get("distinct", False)
        if not isinstance(distinct, bool):
            raise PermissionError("distinct must be boolean")
        database_id = self._database_for_source(
            principal.org_id, source.source_id
        )
        if not isinstance(database_id, str) or not database_id.strip():
            raise PermissionError("Catalog source has no database binding.")
        return KernelReadRequest(
            database_id=database_id.strip(),
            plan=compile_read_plan(
                TypedReadPlan(
                    source_id=source.source_id,
                    table=table.name,
                    columns=columns,
                    predicates=predicates,
                    joins=joins,
                    projections=projections,
                    distinct=distinct,
                    limit=self._limit,
                )
            ),
        )

    @staticmethod
    def _predicates(value: object, known_columns: set[str]) -> tuple[TypedPredicate, ...]:
        if value is None:
            return ()
        if not isinstance(value, (list, tuple)):
            raise PermissionError("predicates must be structured objects")
        result = []
        for item in value:
            if not isinstance(item, Mapping) or set(item) - {"column", "operator", "value"}:
                raise PermissionError("predicate has unknown or invalid fields")
            if item.get("column") not in known_columns:
                raise PermissionError("predicate column is not catalogued")
            operator = item.get("operator")
            if not isinstance(operator, str):
                raise PermissionError("predicate operator is invalid")
            try:
                result.append(TypedPredicate(item["column"], operator, item.get("value")))
            except (ReadPlanError, TypeError) as exc:
                raise PermissionError("predicate is invalid") from exc
        return tuple(result)

    @staticmethod
    def _joins(value: object, source: DataSourceMetadata, table: TableMetadata, sources: tuple[DataSourceMetadata, ...]) -> tuple[TypedJoin, ...]:
        if value is None:
            return ()
        if not isinstance(value, (list, tuple)):
            raise PermissionError("joins must be structured objects")
        relationships = {item.relationship_id: item for item in source.relationships}
        tables = {candidate.table_id: candidate for candidate in source.tables}
        result = []
        for item in value:
            if not isinstance(item, Mapping) or set(item) != {"relationship_id"}:
                raise PermissionError("joins must reference catalog relationships")
            relationship_id = item.get("relationship_id")
            if not isinstance(relationship_id, str):
                raise PermissionError("join relationship is invalid")
            relationship = relationships.get(relationship_id)
            if relationship is None or relationship.from_table_id != table.table_id:
                raise PermissionError("join relationship is not valid for the selected table")
            target = tables.get(relationship.to_table_id)
            if target is None:
                raise PermissionError("join target is not catalogued")
            try:
                result.append(TypedJoin(target.name, relationship.from_column, relationship.to_column))
            except (ReadPlanError, TypeError) as exc:
                raise PermissionError("join relationship is invalid") from exc
        return tuple(result)

    @staticmethod
    def _projections(
        value: object,
        joins: tuple[TypedJoin, ...],
        source: DataSourceMetadata,
        sources: tuple[DataSourceMetadata, ...],
    ) -> tuple[TypedProjection, ...]:
        if value is None:
            return ()
        if not isinstance(value, (list, tuple)) or not all(
            isinstance(item, Mapping) for item in value
        ):
            raise PermissionError("projections must be structured objects")
        joined_tables = {join.table for join in joins}
        table_map = {table.name: table for table in source.tables}
        result = []
        for item in value:
            if set(item) != {"table", "column"}:
                raise PermissionError("projection has unknown or invalid fields")
            target = table_map.get(item.get("table"))
            if target is None or target.name not in joined_tables:
                raise PermissionError("projection table must be a catalogued join target")
            if item.get("column") not in {column.name for column in target.columns}:
                raise PermissionError("projection column is not catalogued")
            try:
                result.append(TypedProjection(target.name, item["column"]))
            except (ReadPlanError, TypeError) as exc:
                raise PermissionError("projection is invalid") from exc
        return tuple(result)


class CatalogMetadataSearch:
    """Answer metadata discovery from the tenant-scoped semantic catalog."""

    def __init__(self, catalog: CatalogReader, *, limit: int = 10) -> None:
        if limit < 1:
            raise ValueError("limit must be positive")
        self._catalog = catalog
        self._limit = limit

    def execute(
        self, principal: Principal, task_id: str, step: ReadPlanStep
    ) -> GovernedCapabilityResult:
        del task_id
        goal_tokens = _goal_tokens(step)
        matches: list[tuple[int, str, str, DataSourceMetadata, TableMetadata]] = []
        for source in _authorized_sources(self._catalog, principal):
            for table in source.tables:
                score = _table_score(table, goal_tokens)
                if goal_tokens and score == 0:
                    continue
                matches.append(
                    (score, source.source_id, table.name, source, table)
                )
        matches.sort(key=lambda match: (-match[0], match[1], match[2]))
        selected = matches[: self._limit]
        rows = tuple(
            {
                "source_id": source.source_id,
                "source_name": source.name,
                "kind": source.kind.value,
                "table": table.name,
                "columns": [column.name for column in table.columns],
            }
            for _score, _source_id, _table_name, source, table in selected
        )
        evidence = tuple(
            Evidence(
                source="semantic-catalog",
                reference=f"catalog:{source.source_id}:{table.name}",
                capability=step.capability,
                metadata={"classification": int(source.classification)},
            )
            for _score, _source_id, _table_name, source, table in selected
        )
        return GovernedCapabilityResult(
            step_id=step.step_id,
            capability=step.capability,
            state=CapabilityResultState.SUCCEEDED,
            value=rows,
            evidence=evidence,
            confidence=1.0,
        )


class GovernedCapabilityRouter:
    """Dispatch each typed step to its server-owned capability adapter."""

    def __init__(self, adapters: Mapping[str, CapabilityAdapter]) -> None:
        self._adapters = dict(adapters)

    def execute(
        self, principal: Principal, task_id: str, step: ReadPlanStep
    ) -> GovernedCapabilityResult:
        adapter = self._adapters.get(step.capability)
        if adapter is None:
            raise PermissionError(f"No governed adapter for {step.capability}.")
        return adapter.execute(principal, task_id, step)
