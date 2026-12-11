"""Kernel QueryExecutor adapter over the shared read-only session core."""

from __future__ import annotations

import asyncio
import os

from connector_execution import (
    SecretReference,
    SecretResolver,
    execute_read_only_statement,
)


class PostgresQueryExecutor:
    """Synchronous executor used behind ASGI worker threads.

    Egress and secret-reference enforcement stay server-owned on the tenant
    binding; validation, secret resolution, credential allowlisting, tenant
    context, read-only transaction, timeout, and row bounding come from
    `connector_execution.execute_read_only_statement`, the single application
    boundary shared with the asynchronous connector entry.
    """

    def __init__(
        self,
        secret_resolver: SecretResolver,
        *,
        connection_factory=None,
        connect_timeout_seconds: float | None = None,
        statement_timeout_seconds: float | None = None,
    ) -> None:
        self._secret_resolver = secret_resolver
        self._connection_factory = connection_factory
        self._connect_timeout_seconds = connect_timeout_seconds
        self._statement_timeout_seconds = statement_timeout_seconds

    def execute(self, binding, query, params):
        if binding.secret_ref is None:
            raise RuntimeError("Tenant database binding has no secret reference.")
        if not binding.allows_target():
            raise PermissionError("Tenant database target is not allowlisted for egress.")
        connect_timeout_seconds = (
            self._connect_timeout_seconds
            if self._connect_timeout_seconds is not None
            else float(os.getenv("ORQESTRA_DB_CONNECT_TIMEOUT", "5"))
        )
        statement_timeout_seconds = (
            self._statement_timeout_seconds
            if self._statement_timeout_seconds is not None
            else float(os.getenv("ORQESTRA_DB_TIMEOUT", "30"))
        )
        return asyncio.run(
            execute_read_only_statement(
                secret_resolver=self._secret_resolver,
                target=binding.target,
                secret_ref=SecretReference(binding.secret_ref),
                org_id=binding.org_id,
                statement=query.sql,
                parameters=params,
                max_rows=5_000,
                connect_timeout_seconds=connect_timeout_seconds,
                statement_timeout_seconds=statement_timeout_seconds,
                connection_factory=self._connection_factory,
            )
        )
