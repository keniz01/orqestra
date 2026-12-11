from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import pytest

from connector_execution import (
    AsyncConnectorRunner,
    BoundExecutionRequest,
    CancellationToken,
    ConnectorBinding,
    ConnectorBindingRegistry,
    ConnectorCancelledError,
    ConnectorIdentity,
    ConnectorResolutionError,
    ConnectorTimeoutError,
    Boto3SecretsManagerResolver,
    SecretsManagerUnavailableError,
    EgressPolicy,
    ExecutionRequest,
    ExecutionTimeout,
    GovernedConnectorRunner,
    SecretReference,
)
from execution_kernel import PolicyDecision, DecisionProvenance
from execution_kernel import Principal


def make_request(**kwargs) -> ExecutionRequest:
    return ExecutionRequest(
        principal=Principal(user_id="user-1", org_id="org-1"),
        database_id="analytics",
        statement="SELECT id FROM customers",
        **kwargs,
    )


def test_connector_egress_can_allow_host_and_port_without_allowing_other_targets():
    policy = EgressPolicy(
        allowed_hosts=frozenset({"db.example.test"}),
        allowed_ports=frozenset({5432}),
    )

    assert policy.allows("postgresql://db.example.test:5432/analytics")
    assert not policy.allows("postgresql://db.example.test:5433/analytics")
    assert not policy.allows("postgresql://other.example.test:5432/analytics")
    assert not policy.allows("postgresql://user:password@db.example.test:5432/analytics")


def make_runner() -> AsyncConnectorRunner:
    return AsyncConnectorRunner(
        ConnectorBindingRegistry(
            {
                ("org-1", "analytics"): ConnectorBinding(
                    identity=ConnectorIdentity("org-1", "analytics", "postgres-1"),
                    target="server-owned-target",
                    secret_ref=SecretReference("connectors/org-1/analytics"),
                    egress_policy=EgressPolicy(frozenset({"server-owned-target"})),
                )
            }
        )
    )


class RowsConnector:
    connector_id = "postgres-1"

    async def execute(self, request: BoundExecutionRequest, cancellation: CancellationToken):
        return [{"id": 1}, {"id": 2}, {"id": 3}]


def test_runner_resolves_server_owned_tenant_database_binding_and_bounds_results():
    result = asyncio.run(
        make_runner().run(
            make_request(max_rows=2),
            RowsConnector(),
            timeout=ExecutionTimeout(1),
        )
    )

    assert result.rows == ({"id": 1}, {"id": 2})
    assert result.truncated is True


def test_cross_tenant_database_binding_is_rejected():
    request = ExecutionRequest(
        principal=Principal(user_id="user-1", org_id="org-2"),
        database_id="analytics",
        statement="SELECT 1",
    )

    with pytest.raises(ConnectorResolutionError):
        asyncio.run(
            make_runner().run(request, RowsConnector(), timeout=ExecutionTimeout(1))
        )


def test_cancellation_stops_connector():
    async def scenario():
        token = CancellationToken()

        class SlowConnector:
            connector_id = "postgres-1"

            async def execute(self, request, cancellation):
                await asyncio.sleep(10)
                return []

        task = asyncio.create_task(
            make_runner().run(
                make_request(), SlowConnector(), timeout=ExecutionTimeout(5), cancellation=token
            )
        )
        await asyncio.sleep(0)
        token.cancel()
        with pytest.raises(ConnectorCancelledError):
            await task

    asyncio.run(scenario())


def test_timeout_stops_connector():
    async def scenario():
        class SlowConnector:
            connector_id = "postgres-1"

            async def execute(self, request, cancellation):
                await asyncio.sleep(10)
                return []

        with pytest.raises(ConnectorTimeoutError):
            await make_runner().run(
                make_request(), SlowConnector(), timeout=ExecutionTimeout(0.001)
            )

    asyncio.run(scenario())


def test_connector_implementation_must_match_server_owned_binding():
    class WrongConnector:
        connector_id = "untrusted"

        async def execute(self, request, cancellation):
            return []

    with pytest.raises(PermissionError, match="allowlisted"):
        asyncio.run(
            make_runner().run(
                make_request(), WrongConnector(), timeout=ExecutionTimeout(1)
            )
        )


def test_connector_target_must_be_explicitly_allowlisted_for_egress():
    bindings = ConnectorBindingRegistry(
        {
            ("org-1", "analytics"): ConnectorBinding(
                identity=ConnectorIdentity("org-1", "analytics", "postgres-1"),
                target="server-owned-target",
                secret_ref=SecretReference("connectors/org-1/analytics"),
                egress_policy=EgressPolicy(frozenset({"different-target"})),
            )
        }
    )

    with pytest.raises(PermissionError, match="egress"):
        asyncio.run(
            AsyncConnectorRunner(bindings).run(
                make_request(), RowsConnector(), timeout=ExecutionTimeout(1)
            )
        )


def test_connector_inputs_and_timeouts_have_server_bounds():
    with pytest.raises(ValueError, match="maximum"):
        ExecutionRequest(
            principal=Principal(user_id="user-1", org_id="org-1"),
            database_id="analytics",
            statement="SELECT " + ("x" * 100_000),
        )
    with pytest.raises(ValueError, match="maximum"):
        make_request(max_rows=100_001)
    with pytest.raises(ValueError, match="at most"):
        ExecutionTimeout(301)
    with pytest.raises(ValueError, match="secret name"):
        SecretReference("")
    with pytest.raises(ValueError, match="at least one target or host"):
        EgressPolicy(frozenset())


def test_secret_manager_resolver_returns_only_json_string_fields():
    class Client:
        def get_secret_value(self, **request):
            assert request == {"SecretId": "connectors/org-1/analytics", "VersionId": "7"}
            return {"SecretString": '{"user":"readonly","password":"secret"}'}

    resolved = asyncio.run(
        Boto3SecretsManagerResolver(client=Client()).resolve(
            SecretReference("connectors/org-1/analytics", version="7")
        )
    )

    assert resolved == {"user": "readonly", "password": "secret"}


def test_secret_manager_resolver_rejects_malformed_secret_payload():
    class Client:
        def get_secret_value(self, **request):
            return {"SecretString": '{"password": 42}'}

    with pytest.raises(RuntimeError, match="JSON object of strings"):
        asyncio.run(
            Boto3SecretsManagerResolver(client=Client()).resolve(
                SecretReference("connectors/org-1/analytics")
            )
        )


def test_secret_manager_unavailable_response_is_sanitized():
    from botocore.exceptions import ClientError

    class Client:
        def get_secret_value(self, **request):
            raise ClientError(
                {"Error": {"Code": "AccessDeniedException", "Message": "private detail"}},
                "GetSecretValue",
            )

    with pytest.raises(SecretsManagerUnavailableError) as error:
        asyncio.run(
            Boto3SecretsManagerResolver(client=Client()).resolve(
                SecretReference("connectors/org-1/analytics")
            )
        )
    assert str(error.value) == "Connector secret is unavailable."
    assert "private detail" not in str(error.value)


@pytest.mark.parametrize(
    "response",
    [
        {"SecretBinary": b"\xff"},
        {"SecretString": "not-json"},
        {"SecretString": '{"password": 42}'},
        [],
    ],
)
def test_secret_manager_invalid_responses_fail_closed_without_payload_details(response):
    class Client:
        def get_secret_value(self, **request):
            return response

    with pytest.raises(SecretsManagerUnavailableError) as error:
        asyncio.run(
            Boto3SecretsManagerResolver(client=Client()).resolve(
                SecretReference("connectors/org-1/analytics")
            )
        )
    assert "private" not in str(error.value)
    assert "password" not in str(error.value)


@pytest.mark.parametrize(
    "parameters",
    [
        {"password": "not-allowed"},
        {"nested": {"api_key": "not-allowed"}},
        {"items": [{"client_secret": "not-allowed"}]},
    ],
)
def test_credential_bearing_inputs_are_rejected(parameters):
    with pytest.raises(ValueError, match="credential-bearing"):
        make_request(parameters=parameters)


def make_governed_runner(policy, events):
    return GovernedConnectorRunner(
        policy=policy,
        bindings=ConnectorBindingRegistry(
            {
                ("org-1", "analytics"): ConnectorBinding(
                    identity=ConnectorIdentity("org-1", "analytics", "postgres-1"),
                    target="server-owned-target",
                    secret_ref=SecretReference("connectors/org-1/analytics"),
                    egress_policy=EgressPolicy(frozenset({"server-owned-target"})),
                )
            }
        ),
        audit_sink=events.append,
    )


class AllowConnector:
    connector_id = "postgres-1"

    async def execute(self, request, cancellation):
        assert request.binding.identity.connector_id == "postgres-1"
        return [{"id": 1}, {"id": 2}, {"id": 3}]


class StaticPolicy:
    def __init__(self, decision):
        self.decision = decision

    def evaluate(self, request):
        return self.decision(request) if callable(self.decision) else self.decision


def test_governed_runner_requires_policy_allow_and_emits_attributable_events():
    events = []
    policy = StaticPolicy(PolicyDecision(True, "Allowed by policy."))
    result = asyncio.run(
        make_governed_runner(policy, events).run(
            make_request(max_rows=2, task_id="task-1"),
            AllowConnector(),
            timeout=ExecutionTimeout(1),
        )
    )

    assert result.rows == ({"id": 1}, {"id": 2})
    assert result.truncated is True
    assert events[0].org_id == "org-1"
    assert events[0].user_id == "user-1"
    assert events[0].task_id == "task-1"
    assert events[-1].event_type == "capability_executed"
    assert events[-1].payload["truncated"] is True


def test_governed_runner_denies_without_calling_connector():
    events = []
    called = False

    class NeverConnector:
        async def execute(self, request, cancellation):
            nonlocal called
            called = True
            return []

    with pytest.raises(PermissionError, match="Denied"):
        asyncio.run(
            make_governed_runner(
                StaticPolicy(PolicyDecision(False, "Denied by policy.")), events
            ).run(make_request(), NeverConnector(), timeout=ExecutionTimeout(1))
        )
    assert called is False
    assert events[-1].decision == "deny"


def test_governed_runner_fails_closed_when_policy_is_unavailable():
    events = []

    def unavailable(request):
        raise ConnectionError("down")

    with pytest.raises(PermissionError, match="unavailable"):
        asyncio.run(
            make_governed_runner(StaticPolicy(unavailable), events).run(
                make_request(), AllowConnector(), timeout=ExecutionTimeout(1)
            )
        )
    assert events[-1].decision == "deny"


def test_governed_runner_rejects_policy_tenant_mismatch():
    events = []
    decision = PolicyDecision(
        True,
        "allowed",
        provenance=DecisionProvenance(
            source="test",
            policy_version="v1",
            decision_id="d1",
            evaluated_at=datetime.now(timezone.utc),
            tenant_id="org-other",
        ),
    )
    with pytest.raises(PermissionError, match="tenant mismatch"):
        asyncio.run(
            make_governed_runner(StaticPolicy(decision), events).run(
                make_request(), AllowConnector(), timeout=ExecutionTimeout(1)
            )
        )


def test_governed_runner_propagates_cancellation_and_timeout():
    events = []

    class SlowConnector:
        connector_id = "postgres-1"

        async def execute(self, request, cancellation):
            await asyncio.sleep(10)
            return []

    async def scenario():
        token = CancellationToken()
        task = asyncio.create_task(
            make_governed_runner(StaticPolicy(PolicyDecision(True, "allowed")), events).run(
                make_request(),
                SlowConnector(),
                timeout=ExecutionTimeout(5),
                cancellation=token,
            )
        )
        await asyncio.sleep(0)
        token.cancel()
        with pytest.raises(ConnectorCancelledError):
            await task
        with pytest.raises(ConnectorTimeoutError):
            await make_governed_runner(
                StaticPolicy(PolicyDecision(True, "allowed")), events
            ).run(make_request(), SlowConnector(), timeout=ExecutionTimeout(0.001))

    asyncio.run(scenario())
