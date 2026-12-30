from __future__ import annotations

from datetime import datetime, timezone

import pytest
from execution_kernel import Principal
from read_workflows import (
    CatalogMetadataSearch,
    CatalogReadPlanBuilder,
    GovernedCapabilityRouter,
    ReadPlanStep,
    SourceDatabaseResolver,
)
from read_workflows.context import ContextScopeError
from semantic_catalog import (
    ColumnMetadata,
    DataSourceMetadata,
    Provenance,
    RelationshipMetadata,
    SourceKind,
    TableMetadata,
)


NOW = datetime(2026, 12, 19, 12, tzinfo=timezone.utc)


def column(
    tenant_id: str, source_id: str, table_id: str, name: str, description: str = ""
) -> ColumnMetadata:
    return ColumnMetadata(
        tenant_id=tenant_id,
        source_id=source_id,
        table_id=table_id,
        name=name,
        data_type="text",
        description=description,
    )


def table(
    tenant_id: str, source_id: str, name: str, columns: tuple[str, ...]
) -> TableMetadata:
    return TableMetadata(
        tenant_id=tenant_id,
        source_id=source_id,
        table_id=f"{source_id}.{name}",
        name=name,
        columns=tuple(
            column(tenant_id, source_id, f"{source_id}.{name}", item)
            for item in columns
        ),
    )


def source(source_id: str = "warehouse", tenant_id: str = "org-1") -> DataSourceMetadata:
    return DataSourceMetadata(
        tenant_id=tenant_id,
        source_id=source_id,
        name="Analytics warehouse",
        kind=SourceKind.WAREHOUSE,
        provenance=Provenance("scanner", source_id, NOW, "catalog-job"),
        tables=(
            table(tenant_id, source_id, "customers", ("customer_id", "region", "segment")),
            table(tenant_id, source_id, "revenue", ("month", "amount", "region")),
        ),
    )


class FakeCatalog:
    def __init__(self, *sources: DataSourceMetadata) -> None:
        self.sources = tuple(sources)

    def read(self, principal, policy=None):
        return tuple(
            item for item in self.sources if item.tenant_id == principal.org_id
        )


class LeakyCatalog:
    def __init__(self, *sources: DataSourceMetadata) -> None:
        self.sources = tuple(sources)

    def read(self, principal, policy=None):
        return self.sources


def principal(org_id: str = "org-1") -> Principal:
    return Principal(user_id="user-1", org_id=org_id, roles=frozenset({"viewer"}))


def test_builder_selects_the_table_and_columns_matching_the_goal():
    builder = CatalogReadPlanBuilder(
        FakeCatalog(source()), lambda org, source: "analytics", limit=50
    )

    request = builder.build(
        principal(),
        ReadPlanStep("read", "data.plan_read_query", {"goal": "monthly revenue"}),
    )

    assert request.database_id == "analytics"
    assert request.plan.sql == (
        'SELECT "month", "amount", "region" FROM "revenue" LIMIT 50'
    )


def test_builder_honors_source_ids_and_fails_closed_for_unknown_sources():
    builder = CatalogReadPlanBuilder(FakeCatalog(source()), lambda org, source: "analytics")

    request = builder.build(
        principal(),
        ReadPlanStep(
            "read",
            "data.plan_read_query",
            {"goal": "revenue", "source_ids": ["warehouse"]},
        ),
    )
    assert '"revenue"' in request.plan.sql

    with pytest.raises(PermissionError):
        builder.build(
            principal(),
            ReadPlanStep(
                "read",
                "data.plan_read_query",
                {"goal": "revenue", "source_ids": ["elsewhere"]},
            ),
        )


def test_builder_fails_closed_without_catalog_metadata():
    builder = CatalogReadPlanBuilder(FakeCatalog(), lambda org, source: "analytics")

    with pytest.raises(PermissionError):
        builder.build(
            principal(),
            ReadPlanStep("read", "data.plan_read_query", {"goal": "revenue"}),
        )


def test_builder_never_reads_another_tenants_catalog():
    builder = CatalogReadPlanBuilder(
        LeakyCatalog(source(tenant_id="org-2")), lambda org, source: "analytics"
    )

    with pytest.raises(ContextScopeError):
        builder.build(
            principal(),
            ReadPlanStep("read", "data.plan_read_query", {"goal": "revenue"}),
        )


def test_metadata_search_returns_goal_matched_tables_with_evidence():
    search = CatalogMetadataSearch(FakeCatalog(source()))

    result = search.execute(
        principal(),
        "task-1",
        ReadPlanStep(
            "discover", "catalog.search_semantic_metadata", {"goal": "revenue region"}
        ),
    )

    assert result.state.value == "succeeded"
    assert [row["table"] for row in result.value] == ["revenue", "customers"]
    assert result.evidence[0].reference == "catalog:warehouse:revenue"
    assert result.evidence[0].source == "semantic-catalog"


def test_metadata_search_is_empty_and_tenant_scoped():
    search = CatalogMetadataSearch(FakeCatalog(source(tenant_id="org-2")))

    result = search.execute(
        principal(),
        "task-1",
        ReadPlanStep("discover", "catalog.search_semantic_metadata", {"goal": "revenue"}),
    )

    assert result.value == ()
    assert result.evidence == ()


def test_router_dispatches_only_registered_capabilities():
    search = CatalogMetadataSearch(FakeCatalog(source()))
    router = GovernedCapabilityRouter({"catalog.search_semantic_metadata": search})

    result = router.execute(
        principal(),
        "task-1",
        ReadPlanStep("discover", "catalog.search_semantic_metadata", {"goal": "revenue"}),
    )
    assert result.step_id == "discover"

    with pytest.raises(PermissionError):
        router.execute(
            principal(),
            "task-1",
            ReadPlanStep("read", "data.plan_read_query", {"goal": "revenue"}),
        )


def test_builder_reads_from_the_database_bound_to_the_selected_source():
    catalog = FakeCatalog(source("warehouse"), source("marketing"))
    resolver = SourceDatabaseResolver(
        {"org-1": {"analytics", "marketing"}}
    ).resolve
    builder = CatalogReadPlanBuilder(catalog, resolver)

    request = builder.build(
        principal(),
        ReadPlanStep(
            "read",
            "data.plan_read_query",
            {"goal": "revenue", "source_ids": ["marketing"]},
        ),
    )

    assert request.database_id == "marketing"


def test_source_database_resolver_fails_closed_for_ambiguous_sources():
    resolver = SourceDatabaseResolver({"org-1": {"analytics", "marketing"}})

    with pytest.raises(PermissionError, match="not bound"):
        resolver.resolve("org-1", "warehouse")
    with pytest.raises(PermissionError, match="no database"):
        resolver.resolve("org-2", "analytics")


def test_source_database_resolver_keeps_single_database_tenants_working():
    resolver = SourceDatabaseResolver({"org-1": {"analytics"}})

    assert resolver.resolve("org-1", "warehouse") == "analytics"
    assert resolver.resolve("org-1", "analytics") == "analytics"


@pytest.mark.parametrize(
    "base,related,base_key,related_key,relationship_id",
    [
        ("tracks", "artists", "artist_id", "id", "track-artist"),
        ("books", "authors", "author_id", "id", "book-author"),
    ],
)
def test_builder_uses_catalog_relationships_for_multiple_domains(
    base, related, base_key, related_key, relationship_id
):
    source_value = DataSourceMetadata(
        tenant_id="org-1",
        source_id="library",
        name="Library",
        kind=SourceKind.DATABASE,
        tables=(
            table("org-1", "library", base, (base_key, "title")),
            table("org-1", "library", related, (related_key, "name")),
        ),
        relationships=(
            RelationshipMetadata(
                tenant_id="org-1", source_id="library", relationship_id=relationship_id,
                from_table_id=f"library.{base}", from_column=base_key,
                to_table_id=f"library.{related}", to_column=related_key,
            ),
        ),
    )
    request = CatalogReadPlanBuilder(
        FakeCatalog(source_value), lambda _org, _source: "library"
    ).build(
        principal(),
        ReadPlanStep(
            "read", "data.plan_read_query",
            {"table": base, "columns": ["title"], "joins": [{"relationship_id": relationship_id}]},
        ),
    )
    assert f'JOIN "{related}"' in request.plan.sql
    assert base not in {"tracks", "books"} or related in {"artists", "authors"}
