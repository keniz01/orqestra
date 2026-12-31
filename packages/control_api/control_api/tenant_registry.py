"""PostgreSQL control-plane tenant binding repository."""

from __future__ import annotations

from typing import Any

import psycopg
from psycopg.rows import dict_row

from execution_kernel import Principal, TenantBinding, TenantBindingRepository, TenantResolutionError, set_tenant_context


class PostgresTenantBindingRepository(TenantBindingRepository):
    """Tenant-scoped runtime repository. Credentials never reside in this table."""

    def __init__(self, dsn: str) -> None:
        if not dsn.strip():
            raise ValueError("dsn must be a non-empty string")
        self._dsn = dsn

    def _connect(self):
        return psycopg.connect(self._dsn, row_factory=dict_row)

    def get_binding(self, principal: Principal, database_id: str) -> TenantBinding:
        if not isinstance(database_id, str) or not database_id.strip():
            raise TenantResolutionError("Database is not available to this tenant.")
        with self._connect() as connection:
            set_tenant_context(connection, principal.org_id)
            row = connection.execute(
                """SELECT org_id, database_id, connector_type, target, secret_ref,
                          status, configuration_version, created_at, updated_at
                   FROM tenant_database_bindings
                   WHERE org_id = %s AND database_id = %s""",
                (principal.org_id, database_id.strip()),
            ).fetchone()
        if row is None or row["status"] != "active":
            raise TenantResolutionError("Database is not available to this tenant.")
        return _binding(row)

    def list_active_bindings(self, principal: Principal) -> tuple[TenantBinding, ...]:
        with self._connect() as connection:
            set_tenant_context(connection, principal.org_id)
            rows = connection.execute(
                """SELECT org_id, database_id, connector_type, target, secret_ref,
                          status, configuration_version, created_at, updated_at
                   FROM tenant_database_bindings
                   WHERE org_id = %s AND status = 'active'
                   ORDER BY database_id""",
                (principal.org_id,),
            ).fetchall()
        return tuple(_binding(row) for row in rows)

    def get_version(self, org_id: str) -> int:
        with self._connect() as connection:
            set_tenant_context(connection, org_id)
            row = connection.execute(
                "SELECT COALESCE(MAX(configuration_version), 0) AS version "
                "FROM tenant_database_bindings WHERE org_id = %s",
                (org_id,),
            ).fetchone()
        return int(row["version"]) if row is not None else 0

    def list_org_ids(self) -> tuple[str, ...]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT DISTINCT org_id FROM tenant_database_bindings ORDER BY org_id"
            ).fetchall()
        return tuple(str(row["org_id"]) for row in rows)


def _binding(row: Any) -> TenantBinding:
    return TenantBinding(
        org_id=row["org_id"],
        database_id=row["database_id"],
        connector_id=row["connector_type"],
        target=row["target"],
        secret_ref=row["secret_ref"],
        status=row["status"],
        configuration_version=row["configuration_version"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )
