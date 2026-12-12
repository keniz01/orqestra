from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from execution_kernel import Principal
from governance import SubmissionError
from semantic_catalog import (
    Classification,
    ColumnMetadata,
    DataSourceMetadata,
    Freshness,
    MetadataIngestionService,
    Provenance,
    SourceKind,
    TableMetadata,
)
from semantic_catalog.openmetadata_sync import CatalogOpenMetadataSync


NOW = datetime(2026, 11, 25, 12, tzinfo=timezone.utc)


def principal(org_id: str = "org-1") -> Principal:
    return Principal(user_id="user-1", org_id=org_id)


def source(tenant_id: str = "org-1") -> DataSourceMetadata:
    return DataSourceMetadata(
        tenant_id=tenant_id,
        source_id="warehouse",
        name="Warehouse",
        kind=SourceKind.WAREHOUSE,
        classification=Classification.INTERNAL,
        provenance=Provenance("scanner", "warehouse", NOW, "catalog-job"),
        freshness=Freshness(NOW, timedelta(hours=1)),
        tables=(
            TableMetadata(
                tenant_id=tenant_id,
                source_id="warehouse",
                table_id="orders",
                name="Orders",
                classification=Classification.INTERNAL,
                provenance=Provenance("scanner", "warehouse.orders", NOW, "catalog-job"),
                columns=(
                    ColumnMetadata(
                        tenant_id=tenant_id,
                        source_id="warehouse",
                        table_id="orders",
                        name="id",
                        data_type="uuid",
                        classification=Classification.PUBLIC,
                        provenance=Provenance("scanner", "warehouse.orders.id", NOW, "catalog-job"),
                    ),
                ),
            ),
        ),
    )


class _RecordingClient:
    def __init__(self, *, fail: bool = False) -> None:
        self.calls: list[dict] = []
        self.fail = fail

    def submit_table(self, principal, *, org_id, database, schema, table, columns, description, service=None):
        self.calls.append(
            {
                "org_id": org_id,
                "database": database,
                "schema": schema,
                "table": table,
                "columns": columns,
                "description": description,
                "service": service,
            }
        )
        if self.fail:
            raise SubmissionError("endpoint rejected")


def test_sync_submits_each_table_scoped_to_the_principal_tenant():
    client = _RecordingClient()
    sync = CatalogOpenMetadataSync(client, database="orqestra", service="svc")  # type: ignore[arg-type]

    assert sync.sync_source(principal(), source()) == 1

    assert client.calls == [
        {
            "org_id": "org-1",
            "database": "orqestra",
            "schema": "warehouse",
            "table": "orders",
            "columns": [("id", "uuid")],
            "description": client.calls[0]["description"],
            "service": "svc",
        }
    ]
    description = client.calls[0]["description"]
    assert "scanner/warehouse" in description
    assert "catalog-job" in description


def test_sync_rejects_cross_tenant_source():
    sync = CatalogOpenMetadataSync(_RecordingClient(), database="orqestra")  # type: ignore[arg-type]
    with pytest.raises(PermissionError):
        sync.sync_source(principal("org-1"), source("org-2"))


def test_ingestion_propagates_sync_failure_fail_closed():
    class _Repo:
        def __init__(self) -> None:
            self.sources: list = []

        def upsert(self, principal, source) -> None:
            self.sources.append(source)

    repo = _Repo()
    sync = CatalogOpenMetadataSync(_RecordingClient(fail=True), database="orqestra")  # type: ignore[arg-type]
    service = MetadataIngestionService(repo, table_sync=sync)  # type: ignore[arg-type]

    with pytest.raises(SubmissionError):
        service.ingest(
            principal(),
            type("Collector", (), {"collect": lambda self, _: (source(),)})(),
        )
    # The local upsert happened first; the failure is explicit, not swallowed.
    assert len(repo.sources) == 1
