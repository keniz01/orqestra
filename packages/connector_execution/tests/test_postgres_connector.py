from __future__ import annotations

import asyncio

import pytest

from connector_execution import (
    AsyncConnectorRunner,
    AsyncPostgresConnector,
    CancellationToken,
    ConnectorBinding,
    ConnectorBindingRegistry,
    ConnectorIdentity,
    EgressPolicy,
    ExecutionTimeout,
    SecretReference,
)
from connector_execution.contracts import BoundExecutionRequest, ExecutionRequest
from execution_kernel import Principal


class Cursor:
    def __init__(self) -> None:
        self.statements: list[tuple[str, object]] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info):
        return None

    async def execute(self, query, params=None):
        self.statements.append((query, params))

    async def fetchmany(self, size):
        assert size == 3
        return [{"amount": 42}]


class Connection:
    def __init__(self) -> None:
        self.cursor_instance = Cursor()
        self.rolled_back = False
        self.closed = False

    def cursor(self):
        return self.cursor_instance

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info):
        return None

    async def rollback(self):
        self.rolled_back = True

    async def close(self):
        self.closed = True


class Factory:
    def __init__(self, connection: Connection) -> None:
        self.connection = connection
        self.target = None
        self.credentials = None

    async def connect(self, target, *, connect_timeout, credentials):
        self.target = (target, connect_timeout)
        self.credentials = credentials
        return self.connection


class Resolver:
    async def resolve(self, reference):
        assert reference.name == "connectors/org-1/analytics"
        return {"user": "readonly", "password": "test-secret"}


def test_postgres_connector_enforces_read_only_session_and_server_binding():
    connection = Connection()
    factory = Factory(connection)
    connector = AsyncPostgresConnector(
        factory,
        statement_timeout_seconds=2,
        secret_resolver=Resolver(),
    )
    request = ExecutionRequest(
        Principal("user-1", "org-1", frozenset({"viewer"})),
        "analytics",
        "SELECT amount FROM revenue",
        max_rows=2,
    )
    bound = BoundExecutionRequest(
        request,
        ConnectorBinding(
            ConnectorIdentity("org-1", "analytics", "postgres"),
            "postgresql://server-owned",
            SecretReference("connectors/org-1/analytics"),
            EgressPolicy(frozenset({"postgresql://server-owned"})),
        ),
    )

    result = asyncio.run(connector.execute(bound, CancellationToken()))

    assert result == ({"amount": 42},)
    assert factory.target == ("postgresql://server-owned", 2)
    assert factory.credentials == {"user": "readonly", "password": "test-secret"}
    assert connection.rolled_back is True
    assert connection.closed is True
    assert connection.cursor_instance.statements == [
        (
            "SELECT set_config('app.org_id', %(org_id)s, true)",
            {"org_id": "org-1"},
        ),
        ("SET TRANSACTION READ ONLY", None),
        ("SET LOCAL statement_timeout = '2000ms'", None),
        ("SELECT amount FROM revenue", {}),
    ]


def test_postgres_connector_rejects_non_read_query_before_connecting():
    factory = Factory(Connection())
    connector = AsyncPostgresConnector(factory, secret_resolver=Resolver())
    request = ExecutionRequest(
        Principal("user-1", "org-1", frozenset({"viewer"})),
        "analytics",
        "DELETE FROM revenue",
    )
    bound = BoundExecutionRequest(
        request,
        ConnectorBinding(
            ConnectorIdentity("org-1", "analytics", "postgres"),
            "postgresql://server-owned",
            SecretReference("connectors/org-1/analytics"),
            EgressPolicy(frozenset({"postgresql://server-owned"})),
        ),
    )

    with pytest.raises(ValueError):
        asyncio.run(connector.execute(bound, CancellationToken()))
    assert factory.target is None


def test_denied_egress_precedes_secret_resolution_and_connection_attempt():
    connection = Connection()
    factory = Factory(connection)

    class CountingResolver:
        called = False

        async def resolve(self, reference):
            self.called = True
            return {"user": "readonly"}

    resolver = CountingResolver()
    connector = AsyncPostgresConnector(factory, secret_resolver=resolver)
    request = ExecutionRequest(
        Principal("user-1", "org-1"), "analytics", "SELECT amount FROM revenue"
    )
    binding = ConnectorBinding(
        ConnectorIdentity("org-1", "analytics", "postgres"),
        "postgresql://not-allowlisted",
        SecretReference("connectors/org-1/analytics"),
        EgressPolicy(frozenset({"postgresql://approved-only"})),
    )
    runner = AsyncConnectorRunner(
        ConnectorBindingRegistry({("org-1", "analytics"): binding})
    )

    with pytest.raises(PermissionError, match="egress"):
        asyncio.run(runner.run(request, connector, timeout=ExecutionTimeout(1)))

    assert resolver.called is False
    assert factory.target is None
