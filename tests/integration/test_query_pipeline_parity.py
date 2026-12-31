"""Parity between the kernel query executor entry and the connector entry.

Both production entries must run the same server-bound read-only session
core so tenant context, validation, secret resolution, credential
allowlisting, transaction read-only enforcement, timeouts, and row bounding
cannot drift apart.
"""

from __future__ import annotations

import asyncio
from typing import Any, Mapping

import pytest

from connector_execution import (
    AsyncPostgresConnector,
    BoundExecutionRequest,
    CancellationToken,
    ConnectorBinding,
    ConnectorIdentity,
    EgressPolicy,
    ExecutionRequest,
    SecretReference,
    execute_read_only_statement,
)
from control_api.query_executor import PostgresQueryExecutor
from execution_kernel import (
    AuditEvent,
    ExecutionKernel,
    Principal,
    QueryPlan,
    SqlValidationError,
    TenantBinding,
    TenantBindingRegistry,
    validate_read_query,
)
from tests.policy_fixtures import StaticPolicyEvaluator


ORG_ID = "org-1"
DATABASE_ID = "analytics"
TARGET = "postgresql://db:5432/app"
SECRET_REF = "connectors/org-1/analytics"
SELECT_SQL = "SELECT id FROM customers WHERE id = %(limit)s"
PARAMS = {"limit": 1}


class FakeCursor:
    def __init__(self, rows: list[Mapping[str, Any]]) -> None:
        self._rows = rows
        self.executed: list[tuple[str, Any]] = []
        self.fetch_sizes: list[int] = []

    async def execute(self, query: str, params: Any = None) -> None:
        self.executed.append((query, params))

    async def fetchmany(self, size: int) -> list[Mapping[str, Any]]:
        self.fetch_sizes.append(size)
        return self._rows[:size]

    async def __aenter__(self) -> "FakeCursor":
        return self

    async def __aexit__(self, *exc_info: object) -> bool:
        return False


class FakeConnection:
    def __init__(self, rows: list[Mapping[str, Any]]) -> None:
        self.cursor_instance = FakeCursor(rows)
        self.rolled_back = False
        self.closed = False

    def cursor(self) -> FakeCursor:
        return self.cursor_instance

    async def rollback(self) -> None:
        self.rolled_back = True

    async def close(self) -> None:
        self.closed = True


class FakeFactory:
    def __init__(self, rows: list[Mapping[str, Any]]) -> None:
        self.calls: list[dict[str, Any]] = []
        self.connection = FakeConnection(rows)

    async def connect(
        self,
        target: str,
        *,
        connect_timeout: float,
        credentials: Mapping[str, str],
    ) -> FakeConnection:
        self.calls.append(
            {
                "target": target,
                "connect_timeout": connect_timeout,
                "credentials": dict(credentials),
            }
        )
        return self.connection


class FakeResolver:
    def __init__(self, credentials: Mapping[str, str] | None = None) -> None:
        self.calls: list[SecretReference] = []
        self._credentials = dict(
            credentials
            if credentials is not None
            else {
                "dbname": "app",
                "host": "db",
                "port": "5432",
                "user": "readonly",
                "password": "server-owned",
            }
        )

    async def resolve(self, reference: SecretReference) -> Mapping[str, str]:
        self.calls.append(reference)
        return dict(self._credentials)


def _connector_entry(
    factory: FakeFactory,
    resolver: FakeResolver,
    *,
    statement: str = SELECT_SQL,
    statement_timeout_seconds: float = 5,
    max_rows: int = 10,
):
    connector = AsyncPostgresConnector(
        connection_factory=factory,
        secret_resolver=resolver,
        statement_timeout_seconds=statement_timeout_seconds,
    )
    request = ExecutionRequest(
        Principal("analyst-1", ORG_ID, frozenset({"analyst"})),
        DATABASE_ID,
        statement,
        dict(PARAMS),
        max_rows=max_rows,
    )
    binding = ConnectorBinding(
        ConnectorIdentity(ORG_ID, DATABASE_ID, "pg"),
        TARGET,
        SecretReference(SECRET_REF),
        EgressPolicy(frozenset({TARGET})),
    )
    return asyncio.run(
        connector.execute(
            BoundExecutionRequest(request=request, binding=binding),
            CancellationToken(),
        )
    )


def _adapter_entry(
    factory: FakeFactory,
    resolver: FakeResolver,
    *,
    binding: Any = None,
    statement: str = SELECT_SQL,
    connect_timeout_seconds: float = 5,
    statement_timeout_seconds: float = 5,
):
    adapter = PostgresQueryExecutor(
        resolver,
        connection_factory=factory,
        connect_timeout_seconds=connect_timeout_seconds,
        statement_timeout_seconds=statement_timeout_seconds,
    )
    tenant_binding = binding or TenantBinding(
        ORG_ID,
        DATABASE_ID,
        "pg",
        TARGET,
        secret_ref=SECRET_REF,
        allowed_hosts=frozenset({"db"}),
        allowed_ports=frozenset({5432}),
    )
    return adapter.execute(tenant_binding, validate_read_query(statement), dict(PARAMS))


def _session_statements(factory: FakeFactory) -> list[str]:
    return [query for query, _ in factory.connection.cursor_instance.executed]


def test_both_entries_share_identical_session_setup_and_results():
    connector_factory = FakeFactory([{"id": 1}, {"id": 2}])
    adapter_factory = FakeFactory([{"id": 1}, {"id": 2}])
    connector_rows = _connector_entry(connector_factory, FakeResolver())
    adapter_rows = _adapter_entry(adapter_factory, FakeResolver())

    expected_statements = [
        "SELECT set_config('app.org_id', %(org_id)s, true)",
        "SET TRANSACTION READ ONLY",
        "SET LOCAL statement_timeout = '5000ms'",
        validate_read_query(SELECT_SQL).sql,
    ]
    assert _session_statements(connector_factory) == expected_statements
    assert _session_statements(adapter_factory) == expected_statements
    assert (
        connector_factory.connection.cursor_instance.executed[0][1]
        == adapter_factory.connection.cursor_instance.executed[0][1]
        == {"org_id": ORG_ID}
    )
    assert (
        connector_factory.connection.cursor_instance.executed[3][1]
        == adapter_factory.connection.cursor_instance.executed[3][1]
        == dict(PARAMS)
    )
    assert connector_factory.calls == adapter_factory.calls
    assert connector_factory.calls[0]["target"] == TARGET
    assert connector_factory.calls[0]["credentials"]["user"] == "readonly"
    assert connector_rows == adapter_rows == ({"id": 1}, {"id": 2})
    for factory in (connector_factory, adapter_factory):
        assert factory.connection.rolled_back is True
        assert factory.connection.closed is True


def test_both_entries_bound_the_fetch_to_max_rows_plus_one():
    connector_factory = FakeFactory([{"id": 1}])
    adapter_factory = FakeFactory([{"id": 1}])
    _connector_entry(connector_factory, FakeResolver(), max_rows=10)
    _adapter_entry(adapter_factory, FakeResolver())
    assert connector_factory.connection.cursor_instance.fetch_sizes == [11]
    assert adapter_factory.connection.cursor_instance.fetch_sizes == [5001]


def test_both_entries_reject_mutations_before_resolving_secrets():
    connector_factory = FakeFactory([])
    adapter_factory = FakeFactory([])
    connector_resolver = FakeResolver()
    adapter_resolver = FakeResolver()

    with pytest.raises(SqlValidationError):
        _connector_entry(
            connector_factory, connector_resolver, statement="DELETE FROM customers"
        )

    with pytest.raises(SqlValidationError):
        _adapter_entry(adapter_factory, adapter_resolver, statement="DELETE FROM customers")

    assert connector_resolver.calls == []
    assert adapter_resolver.calls == []
    assert connector_factory.calls == []
    assert adapter_factory.calls == []


def test_adapter_denies_egress_before_resolving_the_secret():
    factory = FakeFactory([])
    resolver = FakeResolver()

    class DeniedBinding:
        secret_ref = SECRET_REF
        target = TARGET
        org_id = ORG_ID

        def allows_target(self) -> bool:
            return False

    with pytest.raises(PermissionError, match="egress"):
        _adapter_entry(factory, resolver, binding=DeniedBinding())
    assert resolver.calls == []
    assert factory.calls == []


def test_adapter_rejects_bindings_without_a_secret_reference():
    factory = FakeFactory([])
    resolver = FakeResolver()

    class MissingSecretBinding:
        secret_ref = None
        target = TARGET
        org_id = ORG_ID

        def allows_target(self) -> bool:
            return True

    with pytest.raises(RuntimeError, match="secret reference"):
        _adapter_entry(factory, resolver, binding=MissingSecretBinding())
    assert resolver.calls == []
    assert factory.calls == []


def test_default_factory_rejects_unsupported_credential_fields_for_both_entries():
    resolver = FakeResolver({"api_key": "not-a-database-field"})
    with pytest.raises(ValueError, match="unsupported field"):
        asyncio.run(
            execute_read_only_statement(
                secret_resolver=resolver,
                target=TARGET,
                secret_ref=SecretReference(SECRET_REF),
                org_id=ORG_ID,
                statement=SELECT_SQL,
                parameters=dict(PARAMS),
                max_rows=10,
                connect_timeout_seconds=5,
                statement_timeout_seconds=5,
            )
        )

    class DeniedBinding:
        secret_ref = SECRET_REF
        target = TARGET
        org_id = ORG_ID

        def allows_target(self) -> bool:
            return True

    adapter = PostgresQueryExecutor(FakeResolver({"api_key": "not-a-database-field"}))
    with pytest.raises(ValueError, match="unsupported field"):
        adapter.execute(DeniedBinding(), validate_read_query(SELECT_SQL), dict(PARAMS))


def test_kernel_executes_reads_through_the_shared_session_core():
    events: list[AuditEvent] = []
    factory = FakeFactory([{"id": 1}])
    adapter = PostgresQueryExecutor(
        FakeResolver(),
        connection_factory=factory,
        connect_timeout_seconds=5,
        statement_timeout_seconds=5,
    )
    kernel = ExecutionKernel(
        tenants=TenantBindingRegistry(
            {
                (ORG_ID, DATABASE_ID): TenantBinding(
                    ORG_ID,
                    DATABASE_ID,
                    "pg",
                    TARGET,
                    secret_ref=SECRET_REF,
                    allowed_hosts=frozenset({"db"}),
                    allowed_ports=frozenset({5432}),
                )
            }
        ),
        policy=StaticPolicyEvaluator(
            allow_rules=(
                {
                    "capability": "data.execute_read_query",
                    "org_id": ORG_ID,
                    "roles": ("analyst",),
                    "database_id": DATABASE_ID,
                    "tables": ("customers",),
                },
            )
        ),
        executor=adapter,
        audit_sink=events.append,
    )

    result = kernel.execute(
        principal=Principal("analyst-1", ORG_ID, frozenset({"analyst"})),
        database_id=DATABASE_ID,
        plan=QueryPlan(SELECT_SQL, dict(PARAMS)),
    )

    assert result.rows == ({"id": 1},)
    assert _session_statements(factory) == [
        "SELECT set_config('app.org_id', %(org_id)s, true)",
        "SET TRANSACTION READ ONLY",
        "SET LOCAL statement_timeout = '5000ms'",
        validate_read_query(SELECT_SQL).sql,
    ]
    assert [event.event_type for event in events] == [
        "capability_decision",
        "capability_executed",
    ]
    assert all(event.decision == "allow" for event in events)
    assert factory.connection.closed is True


def test_kernel_policy_deny_never_reaches_the_session_core():
    events: list[AuditEvent] = []
    factory = FakeFactory([])
    resolver = FakeResolver()
    adapter = PostgresQueryExecutor(
        resolver,
        connection_factory=factory,
        connect_timeout_seconds=5,
        statement_timeout_seconds=5,
    )
    kernel = ExecutionKernel(
        tenants=TenantBindingRegistry(
            {
                (ORG_ID, DATABASE_ID): TenantBinding(
                    ORG_ID,
                    DATABASE_ID,
                    "pg",
                    TARGET,
                    secret_ref=SECRET_REF,
                    allowed_hosts=frozenset({"db"}),
                    allowed_ports=frozenset({5432}),
                )
            }
        ),
        policy=StaticPolicyEvaluator(allow_rules=()),
        executor=adapter,
        audit_sink=events.append,
    )

    with pytest.raises(PermissionError):
        kernel.execute(
            principal=Principal("analyst-1", ORG_ID, frozenset({"analyst"})),
            database_id=DATABASE_ID,
                plan=QueryPlan(SELECT_SQL, dict(PARAMS)),
        )

    assert resolver.calls == []
    assert factory.calls == []
    assert [event.decision for event in events] == ["deny"]
