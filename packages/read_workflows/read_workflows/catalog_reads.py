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
from .read_plan import TypedReadPlan, compile_read_plan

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

    def __init__(self, databases: Mapping[str, Iterable[str]]) -> None:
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
        bound = self._databases.get(org_id)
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
        goal_tokens = _goal_tokens(step)
        source, table = min(
            (
                (source, table)
                for source in sources
                for table in source.tables
                if table.columns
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
        columns = tuple(
            column.name
            for _index, column in sorted(
                enumerate(table.columns),
                key=lambda item: (
                    -_column_score(item[1], goal_tokens),
                    item[0],
                ),
            )[: self._max_columns]
        )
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
                    limit=self._limit,
                )
            ),
        )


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
