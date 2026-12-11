"""PostgreSQL adapter with defense-in-depth read-only enforcement."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol, cast

from execution_kernel import validate_read_query

from .contracts import BoundExecutionRequest, CancellationToken
from .security import Boto3SecretsManagerResolver, SecretReference, SecretResolver


class AsyncPostgresCursor(Protocol):
    async def execute(self, query: str, params: Mapping[str, Any] | None = None) -> None:
        ...

    async def fetchmany(self, size: int) -> list[Mapping[str, Any]]:
        ...

    async def __aenter__(self) -> "AsyncPostgresCursor":
        ...

    async def __aexit__(self, *exc_info: object) -> None:
        ...


class AsyncPostgresConnection(Protocol):
    def cursor(self) -> AsyncPostgresCursor:
        ...

    async def rollback(self) -> None:
        ...

    async def close(self) -> None:
        ...

    async def __aenter__(self) -> "AsyncPostgresConnection":
        ...

    async def __aexit__(self, *exc_info: object) -> None:
        ...


class AsyncPostgresConnectionFactory(Protocol):
    async def connect(
        self,
        target: str,
        *,
        connect_timeout: float,
        credentials: Mapping[str, str],
    ) -> AsyncPostgresConnection:
        ...


async def execute_read_only_statement(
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
    connection_factory: AsyncPostgresConnectionFactory | None = None,
) -> tuple[Mapping[str, Any], ...]:
    """Run one validated read through the shared server-bound PostgreSQL session.

    This is the single application-boundary implementation of tenant context,
    transaction-level read-only enforcement, statement timeout, credential
    allowlisting, and row bounding. Both the kernel query executor adapter and
    the asynchronous connector entry delegate here so the enforcement order
    cannot drift: validate, resolve the server-owned secret, connect, set the
    tenant context, mark the transaction read-only, apply the timeout, execute,
    and bound the fetch.
    """
    if max_rows < 1:
        raise ValueError("max_rows must be positive")
    if connect_timeout_seconds <= 0 or statement_timeout_seconds <= 0:
        raise ValueError("timeouts must be positive")
    if not isinstance(org_id, str) or not org_id.strip():
        raise ValueError("org_id must be a non-empty string")
    validated = validate_read_query(statement)
    credentials = await secret_resolver.resolve(secret_ref)
    factory = connection_factory or _PsycopgConnectionFactory()
    connection = await factory.connect(
        target,
        connect_timeout=connect_timeout_seconds,
        credentials=credentials,
    )
    timeout_ms = int(statement_timeout_seconds * 1000)
    try:
        async with connection.cursor() as cursor:
            await cursor.execute(
                "SELECT set_config('app.org_id', %(org_id)s, true)",
                {"org_id": org_id},
            )
            await cursor.execute("SET TRANSACTION READ ONLY")
            await cursor.execute(f"SET LOCAL statement_timeout = '{timeout_ms}ms'")
            await cursor.execute(validated.sql, parameters)
            rows = await cursor.fetchmany(max_rows + 1)
            return tuple(dict(row) for row in rows)
    finally:
        await connection.rollback()
        await connection.close()


class AsyncPostgresConnector:
    """Execute one server-bound statement in a read-only PostgreSQL session."""

    def __init__(
        self,
        connection_factory: AsyncPostgresConnectionFactory | None = None,
        *,
        connector_id: str = "postgres",
        statement_timeout_seconds: float = 30,
        secret_resolver: SecretResolver | None = None,
    ) -> None:
        if statement_timeout_seconds <= 0:
            raise ValueError("statement_timeout_seconds must be positive")
        self._factory = connection_factory or _PsycopgConnectionFactory()
        if not connector_id.strip():
            raise ValueError("connector_id must not be empty")
        self.connector_id = connector_id.strip()
        self._statement_timeout_seconds = statement_timeout_seconds
        self._secret_resolver = secret_resolver

    async def execute(
        self,
        request: BoundExecutionRequest,
        cancellation: CancellationToken,
    ) -> tuple[Mapping[str, Any], ...]:
        cancellation.raise_if_cancelled()
        rows = await execute_read_only_statement(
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


class _PsycopgConnectionFactory:
    async def connect(
        self,
        target: str,
        *,
        connect_timeout: float,
        credentials: Mapping[str, str],
    ) -> AsyncPostgresConnection:
        try:
            from psycopg import AsyncConnection
        except ImportError as exc:
            raise RuntimeError(
                "psycopg is required to use AsyncPostgresConnector."
            ) from exc
        allowed = {
            "dbname",
            "host",
            "port",
            "user",
            "password",
            "sslmode",
            "sslrootcert",
            "sslcert",
            "sslkey",
        }
        if any(key not in allowed for key in credentials):
            raise ValueError("Connector secret contains an unsupported field.")
        if any(not isinstance(value, str) or not value for value in credentials.values()):
            raise ValueError("Connector secret values must be non-empty strings.")
        connect_kwargs: dict[str, Any] = {
            "connect_timeout": connect_timeout,
            "row_factory": _dict_row_factory(),
        }
        connect_kwargs.update(credentials)
        # psycopg stubs type connect_timeout as int|str and credential kwargs
        # narrowly; both are runtime-valid psycopg usage here.
        return cast(
            AsyncPostgresConnection,
            await AsyncConnection.connect(target, **connect_kwargs),  # type: ignore[arg-type]
        )


def _dict_row_factory() -> Any:
    try:
        from psycopg.rows import dict_row
    except ImportError as exc:
        raise RuntimeError(
            "psycopg is required to use AsyncPostgresConnector."
        ) from exc
    return dict_row
