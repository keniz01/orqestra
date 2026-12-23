from __future__ import annotations

import asyncio
import os
from decimal import Decimal
from urllib.parse import urlsplit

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


def _base_target() -> str:
    value = os.environ.get("ORQESTRA_TEST_MYSQL_TARGET")
    if not value:
        pytest.skip("MySQL is not running for the live connector test.")
    return value


def _target(database: str) -> str:
    parsed = urlsplit(_base_target())
    return f"mysql://{parsed.hostname}:{parsed.port or 3306}/{database}"


class _Resolver:
    def __init__(self, credentials: dict[str, str]) -> None:
        self._credentials = credentials

    async def resolve(self, reference):
        return self._credentials


def _execute(
    statement: str,
    *,
    user: str,
    password: str,
    database: str,
    max_rows: int = 10,
):
    target = _target(database)
    binding = ConnectorBinding(
        ConnectorIdentity("org-1", "analytics", "mysql"),
        target,
        SecretReference("connectors/org-1/analytics"),
        EgressPolicy(frozenset({target})),
    )
    connector = AsyncMySQLConnector(
        statement_timeout_seconds=5,
        secret_resolver=_Resolver({"user": user, "password": password}),
    )
    request = BoundExecutionRequest(
        ExecutionRequest(
            Principal("user-1", "org-1", frozenset({"viewer"})),
            "analytics",
            statement,
            max_rows=max_rows,
        ),
        binding,
    )
    return asyncio.run(connector.execute(request, CancellationToken()))


def test_live_mysql_connector_reads_only_its_tenant_schema():
    rows = _execute(
        "SELECT id, amount FROM orders ORDER BY id",
        user="tenant_a",
        password="tenant_a_password",
        database="warehouse_a",
    )

    assert [dict(row) for row in rows] == [
        {"id": 1, "amount": Decimal("10.00")},
        {"id": 2, "amount": Decimal("20.00")},
    ]


def test_live_mysql_connector_rejects_mutation_before_connecting():
    with pytest.raises(ValueError):
        _execute(
            "DELETE FROM orders",
            user="tenant_a",
            password="tenant_a_password",
            database="warehouse_a",
        )


def test_live_mysql_tenant_user_cannot_read_another_tenant_schema():
    import pymysql

    with pytest.raises(pymysql.err.OperationalError):
        _execute(
            "SELECT id FROM orders",
            user="tenant_a",
            password="tenant_a_password",
            database="warehouse_b",
        )


def test_live_mysql_tenant_user_has_no_write_privileges():
    import pymysql

    parsed = urlsplit(_base_target())
    connection = pymysql.connect(
        host=parsed.hostname,
        port=parsed.port or 3306,
        user="tenant_a",
        password="tenant_a_password",
        database="warehouse_a",
    )
    try:
        with pytest.raises(pymysql.err.OperationalError):
            with connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO orders (id, amount) VALUES (3, 30.00)"
                )
    finally:
        connection.close()
