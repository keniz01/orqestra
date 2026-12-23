"""MySQL adapter with defense-in-depth read-only enforcement.

MySQL has no row-level security, so tenant isolation relies on the
server-owned binding plus least-privilege, tenant-scoped database users and
schemas provisioned outside this code. This adapter still enforces the same
application-boundary layers as PostgreSQL: read-only SQL validation, a
server-resolved secret with an allowlisted credential shape, a read-only
transaction, a statement timeout, and row bounding.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any, Protocol, cast
from urllib.parse import urlsplit

from execution_kernel import validate_read_query

from .contracts import BoundExecutionRequest, CancellationToken
from .security import Boto3SecretsManagerResolver, SecretReference, SecretResolver

_ALLOWED_CREDENTIAL_FIELDS = frozenset(
    {"user", "password", "ssl_ca", "ssl_cert", "ssl_key"}
)


class MySQLCursor(Protocol):
    def execute(
        self, query: str, params: Mapping[str, Any] | tuple[Any, ...] | None = None
    ) -> None:
        ...

    def fetchmany(self, size: int) -> list[Mapping[str, Any]]:
        ...

    def close(self) -> None:
        ...


class MySQLConnection(Protocol):
    def cursor(self) -> MySQLCursor:
        ...

    def rollback(self) -> None:
        ...

    def close(self) -> None:
        ...


class MySQLConnectionFactory(Protocol):
    def connect(
        self,
        target: str,
        *,
        connect_timeout: float,
        credentials: Mapping[str, str],
    ) -> MySQLConnection:
        ...


async def execute_read_only_mysql_statement(
    *,
    secret_resolver: SecretResolver,
    target: str,
    secret_ref: SecretReference,
    org_id: str,
    statement: str,
    parameters: Mapping[str, Any] | None,
    max_rows: int,
    connect_timeout_seconds: float,
    statement_timeout_seconds: float,
    connection_factory: MySQLConnectionFactory | None = None,
) -> tuple[Mapping[str, Any], ...]:
    """Run one validated read through a tenant-scoped MySQL session.

    MySQL cannot set a policy-enforcing session tenant context like
    PostgreSQL's row-level security. ``org_id`` is recorded on the session for
    audit correlation only; the isolation guarantee comes from the binding and
    the tenant-scoped database user's grants.
    """
    if max_rows < 1:
        raise ValueError("max_rows must be positive")
    if connect_timeout_seconds <= 0 or statement_timeout_seconds <= 0:
        raise ValueError("timeouts must be positive")
    if not isinstance(org_id, str) or not org_id.strip():
        raise ValueError("org_id must be a non-empty string")
    validated = validate_read_query(statement, dialect="mysql")
    credentials = await secret_resolver.resolve(secret_ref)
    factory = connection_factory or _PyMySQLConnectionFactory()
    connection = await asyncio.to_thread(
        factory.connect,
        target,
        connect_timeout=connect_timeout_seconds,
        credentials=credentials,
    )
    timeout_ms = int(statement_timeout_seconds * 1000)

    def _run() -> tuple[Mapping[str, Any], ...]:
        cursor = connection.cursor()
        try:
            cursor.execute("SET @orqestra_org_id = %s", (org_id,))
            cursor.execute(f"SET SESSION max_execution_time = {timeout_ms}")
            cursor.execute("START TRANSACTION READ ONLY")
            cursor.execute(validated.sql, parameters)
            return tuple(dict(row) for row in cursor.fetchmany(max_rows + 1))
        finally:
            cursor.close()
            connection.rollback()
            connection.close()

    return await asyncio.to_thread(_run)


class AsyncMySQLConnector:
    """Execute one server-bound statement in a read-only MySQL session."""

    def __init__(
        self,
        connection_factory: MySQLConnectionFactory | None = None,
        *,
        connector_id: str = "mysql",
        statement_timeout_seconds: float = 30,
        secret_resolver: SecretResolver | None = None,
    ) -> None:
        if statement_timeout_seconds <= 0:
            raise ValueError("statement_timeout_seconds must be positive")
        if not connector_id.strip():
            raise ValueError("connector_id must not be empty")
        self._factory = connection_factory or _PyMySQLConnectionFactory()
        self.connector_id = connector_id.strip()
        self._statement_timeout_seconds = statement_timeout_seconds
        self._secret_resolver = secret_resolver

    async def execute(
        self,
        request: BoundExecutionRequest,
        cancellation: CancellationToken,
    ) -> tuple[Mapping[str, Any], ...]:
        cancellation.raise_if_cancelled()
        rows = await execute_read_only_mysql_statement(
            secret_resolver=self._secret_resolver or Boto3SecretsManagerResolver(),
            target=request.binding.target,
            secret_ref=request.binding.secret_ref,
            org_id=request.binding.identity.org_id,
            statement=request.request.statement,
            parameters=request.request.parameters,
            max_rows=request.request.max_rows,
            connect_timeout_seconds=self._statement_timeout_seconds,
            statement_timeout_seconds=self._statement_timeout_seconds,
            connection_factory=self._factory,
        )
        cancellation.raise_if_cancelled()
        return rows


class _PyMySQLConnectionFactory:
    def connect(
        self,
        target: str,
        *,
        connect_timeout: float,
        credentials: Mapping[str, str],
    ) -> MySQLConnection:
        try:
            import pymysql
            from pymysql.cursors import DictCursor
        except ImportError as exc:
            raise RuntimeError(
                "pymysql is required to use AsyncMySQLConnector."
            ) from exc
        parsed = urlsplit(target)
        if parsed.scheme != "mysql" or parsed.hostname is None:
            raise ValueError("MySQL target must be a mysql:// URL with a host.")
        if parsed.username is not None or parsed.password is not None:
            raise ValueError("MySQL target must not contain credentials.")
        if any(key not in _ALLOWED_CREDENTIAL_FIELDS for key in credentials):
            raise ValueError("Connector secret contains an unsupported field.")
        if any(
            not isinstance(value, str) or not value
            for value in credentials.values()
        ):
            raise ValueError("Connector secret values must be non-empty strings.")
        database = parsed.path.lstrip("/")
        connect_kwargs: dict[str, Any] = {
            "host": parsed.hostname,
            "port": parsed.port or 3306,
            "connect_timeout": max(1, int(connect_timeout)),
            "autocommit": False,
            "cursorclass": DictCursor,
        }
        if database:
            connect_kwargs["database"] = database
        connect_kwargs.update(credentials)
        return cast(MySQLConnection, pymysql.connect(**connect_kwargs))
