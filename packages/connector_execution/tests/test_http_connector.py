from __future__ import annotations

import asyncio

import pytest
from execution_kernel import Principal
from tests.policy_fixtures import StaticPolicyEvaluator

from connector_execution import (
    AsyncHttpApiConnector,
    BoundExecutionRequest,
    CancellationToken,
    ConnectorBinding,
    ConnectorBindingRegistry,
    ConnectorIdentity,
    ConnectorRegistry,
    ConnectorResolutionError,
    EgressPolicy,
    ExecutionRequest,
    ExecutionTimeout,
    GovernedConnectorRunner,
    SecretReference,
)


TARGET = "https://api.example.test"
BINDING = ConnectorBinding(
    identity=ConnectorIdentity("org-1", "analytics", "http"),
    target=TARGET,
    secret_ref=SecretReference("connectors/org-1/api"),
    egress_policy=EgressPolicy(allowed_hosts=frozenset({"api.example.test"})),
)


class FakeTransport:
    def __init__(self, *, status: int = 200, body: bytes = b'[{"id": 1}]') -> None:
        self.status = status
        self.body = body
        self.calls: list[dict] = []

    def get(self, url, *, headers, timeout, max_bytes):
        self.calls.append(
            {
                "url": url,
                "headers": dict(headers),
                "timeout": timeout,
                "max_bytes": max_bytes,
            }
        )
        return self.status, self.body


class FakeSecrets:
    def __init__(self, values: dict[str, str]) -> None:
        self.values = values

    async def resolve(self, reference):
        return self.values


def request(statement: str = "/v1/orders?limit=2") -> ExecutionRequest:
    return ExecutionRequest(
        principal=Principal(user_id="user-1", org_id="org-1"),
        database_id="analytics",
        statement=statement,
    )


def run(connector: AsyncHttpApiConnector, statement: str = "/v1/orders?limit=2"):
    return asyncio.run(
        connector.execute(
            BoundExecutionRequest(request(statement), BINDING),
            CancellationToken(),
        )
    )


def test_reads_the_bound_origin_and_returns_json_rows():
    transport = FakeTransport()

    rows = run(AsyncHttpApiConnector(transport=transport))

    assert rows == ({"id": 1},)
    assert transport.calls[0]["url"] == "https://api.example.test/v1/orders?limit=2"
    assert transport.calls[0]["headers"] == {"Accept": "application/json"}


def test_object_responses_become_a_single_row():
    rows = run(
        AsyncHttpApiConnector(transport=FakeTransport(body=b'{"id": 7}'))
    )

    assert rows == ({"id": 7},)


@pytest.mark.parametrize(
    "statement",
    [
        "http://evil.example.test/v1",
        "//evil.example.test/v1",
        "/../admin",
        "/v1/../../admin",
        "/v1/orders#fragment",
        "/v1/orders with space",
        "/v1\\admin",
        "v1/orders",
        "",
    ],
)
def test_rejects_paths_that_escape_or_are_not_relative(statement):
    transport = FakeTransport()

    with pytest.raises((PermissionError, ValueError)):
        run(AsyncHttpApiConnector(transport=transport), statement)

    assert transport.calls == []


def test_rejects_non_success_status():
    with pytest.raises(RuntimeError, match="status 404"):
        run(AsyncHttpApiConnector(transport=FakeTransport(status=404)))


@pytest.mark.parametrize(
    "body",
    [b"not-json", b"[1, 2]", b'"text"', b"null"],
)
def test_rejects_responses_that_are_not_objects(body):
    with pytest.raises(RuntimeError):
        run(AsyncHttpApiConnector(transport=FakeTransport(body=body)))


def test_sends_bearer_token_from_the_server_owned_secret():
    transport = FakeTransport()

    run(
        AsyncHttpApiConnector(
            transport=transport,
            secret_resolver=FakeSecrets({"bearer_token": "abc123"}),
        )
    )

    assert transport.calls[0]["headers"]["Authorization"] == "Bearer abc123"


@pytest.mark.parametrize(
    "values",
    [
        {"password": "abc"},
        {"bearer_token": "bad\ntoken"},
        {"bearer_token": " padded "},
    ],
)
def test_rejects_unsupported_or_malformed_secret_values(values):
    with pytest.raises(ValueError):
        run(
            AsyncHttpApiConnector(
                transport=FakeTransport(),
                secret_resolver=FakeSecrets(values),
            )
        )


def test_registry_registers_and_resolves_connectors_by_id():
    connector = AsyncHttpApiConnector(transport=FakeTransport())
    registry = ConnectorRegistry([connector])

    assert registry.require("http") is connector
    with pytest.raises(ConnectorResolutionError):
        registry.require("postgres")
    with pytest.raises(ValueError):
        registry.register(connector)


def test_governed_runner_resolves_the_registered_connector():
    transport = FakeTransport()
    runner = GovernedConnectorRunner(
        policy=StaticPolicyEvaluator(
            allow_rules=(
                {
                    "capability": "data.execute_read_query",
                    "org_id": "org-1",
                    "database_id": "analytics",
                },
            )
        ),
        bindings=ConnectorBindingRegistry({("org-1", "analytics"): BINDING}),
        audit_sink=lambda event: None,
        connectors=ConnectorRegistry(
            [AsyncHttpApiConnector(transport=transport)]
        ),
    )

    result = asyncio.run(runner.run(request(), timeout=ExecutionTimeout(1)))

    assert result.rows == ({"id": 1},)
    assert transport.calls[0]["url"] == "https://api.example.test/v1/orders?limit=2"


def test_governed_runner_denies_an_unregistered_connector():
    events = []
    runner = GovernedConnectorRunner(
        policy=StaticPolicyEvaluator(
            allow_rules=(
                {
                    "capability": "data.execute_read_query",
                    "org_id": "org-1",
                    "database_id": "analytics",
                },
            )
        ),
        bindings=ConnectorBindingRegistry({("org-1", "analytics"): BINDING}),
        audit_sink=events.append,
        connectors=ConnectorRegistry(),
    )

    with pytest.raises(PermissionError):
        asyncio.run(runner.run(request(), timeout=ExecutionTimeout(1)))

    assert events[-1].decision == "deny"
