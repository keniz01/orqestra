"""Catalog-to-OpenMetadata ownership transfer sync (Wave 3-C).

After cutover, OpenMetadata is the source of truth for catalog
provenance/freshness; the local PostgreSQL catalog remains the retained
adapter/cache. Every table is submitted through the fail-closed,
redact-before-send governance client: a submission failure propagates and
is audited, never silently skipped.
"""

from __future__ import annotations

from typing import Protocol

from execution_kernel import Principal

from .models import DataSourceMetadata


class _TableSubmitter(Protocol):
    """The subset of the governance submission client used for table sync."""

    def submit_table(
        self,
        principal: Principal,
        *,
        org_id: str,
        database: str,
        schema: str,
        table: str,
        columns: list[tuple[str, str]],
        description: str,
        service: str | None = None,
    ) -> None:
        ...


def _table_description(source: DataSourceMetadata, table) -> str:
    columns = ", ".join(
        f"{column.name}:{column.data_type}/{column.classification.name}"
        for column in table.columns
    )
    provenance = source.provenance
    provenance_text = (
        f"provenance {provenance.source_system}/{provenance.source_object} "
        f"by {provenance.collector}"
        if provenance is not None
        else "provenance unavailable"
    )
    freshness = source.freshness
    freshness_text = (
        f"refreshed {freshness.last_refreshed_at.isoformat()}"
        if freshness is not None
        else "refresh time unavailable"
    )
    return (
        f"Catalog table {table.table_id} from source {source.source_id} "
        f"({source.kind.value}, classification={source.classification.name}); "
        f"columns: {columns or 'none'}; {provenance_text}; {freshness_text}."
    )


class CatalogOpenMetadataSync:
    """Submit every catalog table to OpenMetadata under the caller's tenant."""

    def __init__(
        self, client: _TableSubmitter, *, database: str, service: str | None = None
    ) -> None:
        if not database or not database.strip():
            raise ValueError("database must be a non-empty string")
        self._client = client
        self._database = database.strip()
        self._service = service.strip() if service and service.strip() else None

    def sync_source(self, principal: Principal, source: DataSourceMetadata) -> int:
        if source.tenant_id != principal.org_id:
            raise PermissionError("Catalog sync is not authorized for this tenant.")
        submitted = 0
        for table in source.tables:
            self._client.submit_table(
                principal,
                org_id=principal.org_id,
                database=self._database,
                schema=source.source_id,
                table=table.table_id,
                columns=[(column.name, column.data_type) for column in table.columns],
                description=_table_description(source, table),
                service=self._service,
            )
            submitted += 1
        return submitted
