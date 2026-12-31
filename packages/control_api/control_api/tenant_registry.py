"""PostgreSQL control-plane tenant binding repository."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol

import psycopg
from psycopg.rows import dict_row

from execution_kernel import BindingChangeEvent, Principal, TenantBinding, TenantBindingRepository, TenantResolutionError, set_tenant_context


class TenantBindingAdminRepository(Protocol):
    """Administrative binding mutations kept separate from runtime lookup."""

    def upsert_binding(
        self, *, org_id: str, database_id: str, connector_type: str,
        target: str, secret_ref: str, expected_version: int | None = None
    ) -> TenantBinding:
        ...

    def set_status(
        self, *, org_id: str, database_id: str, status: str,
        expected_version: int | None = None
    ) -> TenantBinding:
        ...


class PostgresTenantBindingRepository(TenantBindingRepository, TenantBindingAdminRepository):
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

    def events_since(self, org_id: str, event_id: int) -> tuple[BindingChangeEvent, ...]:
        if event_id < 0:
            raise ValueError("event ID must not be negative")
        with self._connect() as connection:
            set_tenant_context(connection, org_id)
            rows = connection.execute(
                """SELECT org_id, database_id, configuration_version, event_type,
                          occurred_at, event_id
                   FROM tenant_binding_events
                   WHERE org_id = %s AND event_id > %s
                   ORDER BY event_id""",
                (org_id, event_id),
            ).fetchall()
        return tuple(
            BindingChangeEvent(
                org_id=row["org_id"],
                database_id=row["database_id"],
                configuration_version=row["configuration_version"],
                event_type=row["event_type"],
                occurred_at=row["occurred_at"],
                event_id=row["event_id"],
            )
            for row in rows
        )

    def list_org_ids(self) -> tuple[str, ...]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT DISTINCT org_id FROM tenant_database_bindings ORDER BY org_id"
            ).fetchall()
        return tuple(str(row["org_id"]) for row in rows)

    def upsert_binding(
        self, *, org_id: str, database_id: str, connector_type: str,
        target: str, secret_ref: str, expected_version: int | None = None
    ) -> TenantBinding:
        return self._mutate(
            org_id=org_id, database_id=database_id, expected_version=expected_version,
            values={"connector_type": connector_type, "target": target,
                    "secret_ref": secret_ref},
        )

    def set_status(
        self, *, org_id: str, database_id: str, status: str,
        expected_version: int | None = None
    ) -> TenantBinding:
        if status not in {"provisioning", "active", "disabled", "retiring"}:
            raise ValueError("status is not supported")
        return self._mutate(
            org_id=org_id, database_id=database_id, expected_version=expected_version,
            values={"status": status},
        )

    def _mutate(
        self, *, org_id: str, database_id: str, expected_version: int | None,
        values: Mapping[str, str]
    ) -> TenantBinding:
        if not org_id.strip() or not database_id.strip():
            raise ValueError("binding identity must be non-empty")
        with self._connect() as connection:
            set_tenant_context(connection, org_id)
            current = connection.execute(
                """SELECT org_id, database_id, connector_type, target, secret_ref,
                          status, configuration_version, created_at, updated_at
                   FROM tenant_database_bindings
                   WHERE org_id = %s AND database_id = %s
                   FOR UPDATE""",
                (org_id, database_id),
            ).fetchone()
            if expected_version is not None and (
                current is None or current["configuration_version"] != expected_version
            ):
                raise ValueError("tenant binding configuration version conflict")
            version = 1 if current is None else current["configuration_version"] + 1
            if "status" in values:
                connection.execute(
                    """UPDATE tenant_database_bindings
                       SET status = %s, configuration_version = %s
                       WHERE org_id = %s AND database_id = %s""",
                    (values["status"], version, org_id, database_id),
                )
            else:
                status = current["status"] if current is not None else "provisioning"
                connection.execute(
                    """INSERT INTO tenant_database_bindings
                       (org_id, database_id, connector_type, target, secret_ref,
                        status, configuration_version)
                       VALUES (%s, %s, %s, %s, %s, %s, %s)
                       ON CONFLICT (org_id, database_id) DO UPDATE SET
                         connector_type = EXCLUDED.connector_type,
                         target = EXCLUDED.target, secret_ref = EXCLUDED.secret_ref,
                         configuration_version = EXCLUDED.configuration_version""",
                    (org_id, database_id, values["connector_type"], values["target"],
                     values["secret_ref"], status, version),
                )
            row = connection.execute(
                """SELECT org_id, database_id, connector_type, target, secret_ref,
                          status, configuration_version, created_at, updated_at
                   FROM tenant_database_bindings
                   WHERE org_id = %s AND database_id = %s""",
                (org_id, database_id),
            ).fetchone()
            if row is None:
                raise RuntimeError("binding mutation did not return a row")
            event_type = "binding.created" if current is None else (
                f"binding.{values['status']}" if "status" in values else "binding.updated"
            )
            connection.execute(
                """INSERT INTO tenant_binding_events
                   (org_id, database_id, configuration_version, event_type)
                   VALUES (%s, %s, %s, %s)
                   ON CONFLICT (org_id, database_id, configuration_version) DO NOTHING""",
                (org_id, database_id, row["configuration_version"], event_type),
            )
            connection.commit()
            return _binding(row)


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
