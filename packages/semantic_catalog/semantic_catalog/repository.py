"""Durable tenant-scoped semantic catalog persistence."""

from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Protocol

from execution_kernel import Principal
from governance import GovernanceEvent, GovernanceLedger

from .catalog import CatalogPolicy, CatalogScopeError
from .models import (
    Classification,
    ColumnMetadata,
    DataSourceMetadata,
    Freshness,
    Provenance,
    SourceKind,
    TableMetadata,
    RelationshipMetadata,
)


class CatalogRepository(Protocol):
    """Persistence contract for catalog sources."""

    def upsert(self, principal: Principal, source: DataSourceMetadata) -> None:
        ...

    def read(
        self,
        principal: Principal,
        policy: CatalogPolicy | None = None,
    ) -> tuple[DataSourceMetadata, ...]:
        ...

    def get_source(
        self,
        principal: Principal,
        source_id: str,
        policy: CatalogPolicy | None = None,
    ) -> DataSourceMetadata:
        ...


class MetadataCollector(Protocol):
    """Connector-neutral source metadata collector."""

    def collect(self, principal: Principal) -> Iterable[DataSourceMetadata]:
        ...


class TableSync(Protocol):
    """Post-upsert catalog sync hook (e.g. OpenMetadata ownership transfer)."""

    def sync_source(self, principal: Principal, source: DataSourceMetadata) -> int:
        ...


class MetadataIngestionService:
    """Persist metadata collected for the trusted tenant principal."""

    def __init__(
        self,
        repository: CatalogRepository,
        ledger: GovernanceLedger | None = None,
        *,
        table_sync: TableSync | None = None,
    ) -> None:
        self._repository = repository
        self._ledger = ledger
        self._table_sync = table_sync

    def ingest(
        self,
        principal: Principal,
        collector: MetadataCollector,
    ) -> tuple[DataSourceMetadata, ...]:
        sources = tuple(collector.collect(principal))
        if any(source.tenant_id != principal.org_id for source in sources):
            raise CatalogScopeError("collector returned metadata for another tenant")
        for source in sources:
            provenance = _require_provenance(source)
            self._repository.upsert(principal, source)
            if self._ledger is not None:
                self._ledger.append(
                    GovernanceEvent(
                        event_id=f"catalog.ingested:{source.tenant_id}:{source.source_id}",
                        org_id=source.tenant_id,
                        event_type="catalog.ingested",
                        actor_user_id=principal.user_id,
                        decision="allow",
                        reason="Catalog metadata ingested.",
                        capability="semantic_catalog.ingest",
                        payload={
                            "source_id": source.source_id,
                            "source_kind": source.kind.value,
                            "source_system": provenance.source_system,
                            "source_object": provenance.source_object,
                            "collector": provenance.collector,
                        },
                    )
                )
            if self._table_sync is not None:
                # Fail-closed: a sync failure propagates (audited by the
                # submission client) instead of reporting a clean ingest.
                self._table_sync.sync_source(principal, source)
        return sources


def _require_provenance(source: DataSourceMetadata) -> Provenance:
    if source.provenance is None:
        raise ValueError("source provenance is required for ingestion")
    provenance = source.provenance
    for table in source.tables:
        if table.provenance is None:
            raise ValueError("table provenance is required for ingestion")
        for column in table.columns:
            if column.provenance is None:
                raise ValueError("column provenance is required for ingestion")
    return provenance


def _require_write_scope(principal: Principal, source: DataSourceMetadata) -> None:
    if principal.org_id != source.tenant_id:
        raise CatalogScopeError("catalog source belongs to another tenant")


def _timestamp(value: datetime) -> str:
    return value.isoformat()


def _datetime(value: str) -> datetime:
    return datetime.fromisoformat(value)


def _freshness_json(value: Freshness | None) -> dict[str, object] | None:
    if value is None:
        return None
    return {"last_refreshed_at": _timestamp(value.last_refreshed_at), "max_age_seconds": value.max_age.total_seconds()}


def _freshness(value: str | None) -> Freshness | None:
    if value is None:
        return None
    data = json.loads(value)
    return Freshness(_datetime(str(data["last_refreshed_at"])), timedelta(seconds=float(data["max_age_seconds"])))


def _provenance_json(value: Provenance | None) -> dict[str, object] | None:
    if value is None:
        return None
    return {
        "source_system": value.source_system,
        "source_object": value.source_object,
        "collected_at": _timestamp(value.collected_at),
        "collector": value.collector,
    }


def _provenance(value: str | None) -> Provenance | None:
    if value is None:
        return None
    data = json.loads(value)
    return Provenance(
        str(data["source_system"]),
        str(data["source_object"]),
        _datetime(str(data["collected_at"])),
        str(data["collector"]),
    )


def _serialize_source(source: DataSourceMetadata) -> str:
    return json.dumps(
        {
            "tenant_id": source.tenant_id,
            "source_id": source.source_id,
            "name": source.name,
            "kind": source.kind.value,
            "classification": int(source.classification),
            "description": source.description,
            "provenance": _provenance_json(source.provenance),
            "freshness": _freshness_json(source.freshness),
            "tables": [
                {
                    "tenant_id": table.tenant_id,
                    "source_id": table.source_id,
                    "table_id": table.table_id,
                    "name": table.name,
                    "classification": int(table.classification),
                    "description": table.description,
                    "provenance": _provenance_json(table.provenance),
                    "freshness": _freshness_json(table.freshness),
                    "columns": [
                        {
                            "tenant_id": column.tenant_id,
                            "source_id": column.source_id,
                            "table_id": column.table_id,
                            "name": column.name,
                            "data_type": column.data_type,
                            "classification": int(column.classification),
                            "nullable": column.nullable,
                            "description": column.description,
                            "provenance": _provenance_json(column.provenance),
                            "freshness": _freshness_json(column.freshness),
                        }
                        for column in table.columns
                    ],
                }
                for table in source.tables
            ],
            "relationships": [
                {
                    "tenant_id": relationship.tenant_id,
                    "source_id": relationship.source_id,
                    "relationship_id": relationship.relationship_id,
                    "from_table_id": relationship.from_table_id,
                    "from_column": relationship.from_column,
                    "to_table_id": relationship.to_table_id,
                    "to_column": relationship.to_column,
                    "relationship_type": relationship.relationship_type,
                    "description": relationship.description,
                }
                for relationship in source.relationships
            ],
        },
        separators=(",", ":"),
        sort_keys=True,
    )


def _deserialize_source(value: str) -> DataSourceMetadata:
    data = json.loads(value)
    tables = tuple(
        TableMetadata(
            tenant_id=str(table["tenant_id"]),
            source_id=str(table["source_id"]),
            table_id=str(table["table_id"]),
            name=str(table["name"]),
            classification=Classification(int(table["classification"])),
            description=str(table["description"]),
            provenance=_provenance(json.dumps(table["provenance"]) if table["provenance"] is not None else None),
            freshness=_freshness(json.dumps(table["freshness"]) if table["freshness"] is not None else None),
            columns=tuple(
                ColumnMetadata(
                    tenant_id=str(column["tenant_id"]),
                    source_id=str(column["source_id"]),
                    table_id=str(column["table_id"]),
                    name=str(column["name"]),
                    data_type=str(column["data_type"]),
                    classification=Classification(int(column["classification"])),
                    nullable=bool(column["nullable"]),
                    description=str(column["description"]),
                    provenance=_provenance(json.dumps(column["provenance"]) if column["provenance"] is not None else None),
                    freshness=_freshness(json.dumps(column["freshness"]) if column["freshness"] is not None else None),
                )
                for column in table["columns"]
            ),
        )
        for table in data["tables"]
    )
    relationships = tuple(
        RelationshipMetadata(
            tenant_id=str(item["tenant_id"]),
            source_id=str(item["source_id"]),
            relationship_id=str(item["relationship_id"]),
            from_table_id=str(item["from_table_id"]),
            from_column=str(item["from_column"]),
            to_table_id=str(item["to_table_id"]),
            to_column=str(item["to_column"]),
            relationship_type=str(item.get("relationship_type", "related")),
            description=str(item.get("description", "")),
        )
        for item in data.get("relationships", [])
    )
    return DataSourceMetadata(
        tenant_id=str(data["tenant_id"]),
        source_id=str(data["source_id"]),
        name=str(data["name"]),
        kind=SourceKind(str(data["kind"])),
        classification=Classification(int(data["classification"])),
        description=str(data["description"]),
        provenance=_provenance(json.dumps(data["provenance"]) if data["provenance"] is not None else None),
        freshness=_freshness(json.dumps(data["freshness"]) if data["freshness"] is not None else None),
        tables=tables,
        relationships=relationships,
    )
