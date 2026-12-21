from __future__ import annotations

import json
from datetime import datetime, timezone
from decimal import Decimal

from control_api.mcp_endpoint import McpHttpEndpoint
from execution_kernel import (
    AgentIdentity,
    AuditEvent,
    DelegationTokenIssuer,
    DelegationTokenVerifier,
    GOVERNED_READ_CAPABILITY,
    McpGovernedReadServer,
    Principal,
    QueryResult,
)

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
SECRET = b"k" * 32


class _Registry:
    def __init__(self, identity: AgentIdentity) -> None:
        self._identity = identity

    def get(self, org_id, agent_id):
        if (org_id, agent_id) == (
            self._identity.org_id,
            self._identity.agent_id,
        ):
            return self._identity
        return None


def _endpoint(execute=None, audit_sink=None):
    identity = AgentIdentity(
        agent_id="agent-1",
        org_id="org-1",
        owner_user_id="owner-1",
        allowed_capabilities=frozenset({GOVERNED_READ_CAPABILITY}),
    )
    verifier = DelegationTokenVerifier(
        SECRET, _Registry(identity), clock=lambda: NOW
    )
    issuer = DelegationTokenIssuer(SECRET, clock=lambda: NOW)
    token = issuer.issue(
        Principal("user-1", "org-1", frozenset({"viewer"})),
        identity,
        task_id="task-1",
        capabilities=(GOVERNED_READ_CAPABILITY,),
    )
    calls = []

    def default_execute(principal, context, database_id, plan):
        calls.append((principal, context, database_id, plan))
        return QueryResult(
            rows=({"amount": Decimal("42.50")},), truncated=False, result_bytes=7
        )

    server = McpGovernedReadServer(
        verifier=verifier,
        execute=execute or default_execute,
        audit_sink=audit_sink,
    )
    return McpHttpEndpoint(server, verifier), token, calls


def _initialize() -> bytes:
    return json.dumps(
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
    ).encode()


def _tool_call(token: str) -> bytes:
    return json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "governed_read",
                "arguments": {
                    "delegation_token": token,
                    "database_id": "analytics",
                    "sql": "SELECT amount FROM revenue",
                },
            },
        }
    ).encode()


def test_transport_requires_a_valid_bearer_token():
    endpoint, token, _ = _endpoint()

    for authorization in (None, "Bearer wrong", token):
        status, _ = endpoint.handle(
            authorization=authorization, body=_initialize()
        )
        assert status == 401
    status, payload = endpoint.handle(
        authorization=f"Bearer {token}", body=_initialize()
    )
    assert status == 200
    assert payload["result"]["protocolVersion"]


def test_transport_rejects_invalid_json_and_non_object_messages():
    endpoint, token, _ = _endpoint()
    authorization = f"Bearer {token}"

    assert endpoint.handle(authorization=authorization, body=b"{")[0] == 400
    assert (
        endpoint.handle(authorization=authorization, body=b"[]")[0] == 400
    )


def test_tool_calls_execute_through_the_kernel_and_audit():
    audit: list[AuditEvent] = []
    endpoint, token, calls = _endpoint(audit_sink=audit.append)

    status, payload = endpoint.handle(
        authorization=f"Bearer {token}", body=_tool_call(token)
    )

    assert status == 200
    assert payload["result"]["isError"] is False
    assert len(calls) == 1
    assert calls[0][2] == "analytics"
    assert [event.event_type for event in audit] == ["delegation_decision"]
    assert audit[0].decision == "allow"


def test_kernel_denials_become_tool_errors_with_deny_audit():
    audit: list[AuditEvent] = []

    def deny(principal, context, database_id, plan):
        raise PermissionError("cross-tenant read")

    endpoint, token, _ = _endpoint(execute=deny, audit_sink=audit.append)

    status, payload = endpoint.handle(
        authorization=f"Bearer {token}", body=_tool_call(token)
    )

    assert status == 200
    assert payload["result"]["isError"] is True
    assert audit[-1].decision == "deny"


def test_notifications_return_no_payload():
    endpoint, token, _ = _endpoint()

    status, payload = endpoint.handle(
        authorization=f"Bearer {token}",
        body=json.dumps(
            {"jsonrpc": "2.0", "method": "notifications/initialized"}
        ).encode(),
    )

    assert status == 204
    assert payload is None
