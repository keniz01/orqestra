from __future__ import annotations

import asyncio

import pytest

from connector_execution import (
    AsyncMySQLConnector,
    CancellationToken,
    ConnectorBinding,
    ConnectorIdentity,
    EgressPolicy,
    SecretReference,
)
from connector_execution.contracts import BoundExecutionRequest, ExecutionRequest
from execution_kernel import Principal


class Cursor:
    def __init__(self) -> None:
        self.statements: list[tuple[str, object]] = []
        self.closed = False

    def execute(self, query, params=None):
        self.statements.append((query, params))

    def fetchmany(self, size):
        assert size == 3
        return [{"amount": 42}]

    def close(self):
        self.closed = True


class Connection:
    def __init__(self) -> None:
        self.cursor_instance = Cursor()
        self.rolled_back = False
        self.closed = False

    def cursor(self):
        return self.cursor_instance

    def rollback(self):
        self.rolled_back = True

    def close(self):
        self.closed = True


class Factory:
    def __init__(self, connection: Connection) -> None:
        self.connection = connection
        self.target = None
        self.credentials = None

    def connect(self, target, *, connect_timeout, credentials):
        self.target = (target, connect_timeout)
        self.credentials = credentials
        return self.connection


class Resolver:
    async def resolve(self, reference):
        assert reference.name == "connectors/org-1/analytics"
        return {"user": "readonly", "password": "test-secret"}


def bound(statement: str, max_rows: int = 2) -> BoundExecutionRequest:
    return BoundExecutionRequest(
        ExecutionRequest(
            Principal("user-1", "org-1", frozenset({"viewer"})),
            "analytics",
            statement,
            max_rows=max_rows,
        ),
        ConnectorBinding(
            ConnectorIdentity("org-1", "analytics", "mysql"),
            "mysql://server-owned:3306/warehouse",
            SecretReference("connectors/org-1/analytics"),
            EgressPolicy(frozenset({"mysql://server-owned:3306/warehouse"})),
        ),
    )


def test_mysql_connector_enforces_read_only_session_and_server_binding():
    connection = Connection()
    factory = Factory(connection)
    connector = AsyncMySQLConnector(
        factory,
        statement_timeout_seconds=2,
        secret_resolver=Resolver(),
    )

    result = asyncio.run(
        connector.execute(bound("SELECT amount FROM revenue"), CancellationToken())
    )

    assert result == ({"amount": 42},)
    assert factory.target == ("mysql://server-owned:3306/warehouse", 2)
    assert factory.credentials == {"user": "readonly", "password": "test-secret"}
    assert connection.rolled_back is True
    assert connection.closed is True
    assert connection.cursor_instance.closed is True
    assert connection.cursor_instance.statements == [
        ("SET @orqestra_org_id = %s", ("org-1",)),
        ("SET SESSION max_execution_time = 2000", None),
        ("START TRANSACTION READ ONLY", None),
        ("SELECT amount FROM revenue", {}),
    ]


def test_mysql_connector_rejects_non_read_query_before_connecting():
    factory = Factory(Connection())
    connector = AsyncMySQLConnector(factory, secret_resolver=Resolver())

    with pytest.raises(ValueError):
        asyncio.run(
            connector.execute(bound("DELETE FROM revenue"), CancellationToken())
        )

    assert factory.target is None


def test_mysql_connector_rejects_select_into_outfile_before_connecting():
    factory = Factory(Connection())
    connector = AsyncMySQLConnector(factory, secret_resolver=Resolver())

    with pytest.raises(ValueError):
        asyncio.run(
            connector.execute(
                bound("SELECT amount INTO OUTFILE '/tmp/export' FROM revenue"),
                CancellationToken(),
            )
        )

    assert factory.target is None
