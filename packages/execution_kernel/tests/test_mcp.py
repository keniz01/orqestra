from __future__ import annotations

import json
from datetime import datetime, timezone
from decimal import Decimal

from execution_kernel import (
    AgentIdentity,
    AuditEvent,
    DelegationTokenIssuer,
    DelegationTokenVerifier,
    McpGovernedReadServer,
    Principal,
    QueryResult,
)

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
SECRET = b"k" * 32
CAPABILITY = "data.execute_read_query"


class Registry:
    def __init__(self, identity: AgentIdentity) -> None:
        self._identity = identity

    def get(self, org_id, agent_id):
        if (org_id, agent_id) == (
            self._identity.org_id,
            self._identity.agent_id,
        ):
            return self._identity
        return None


def build(execute=None, audit_sink=None):
    identity = AgentIdentity(
        agent_id="agent-1",
        org_id="org-1",
        owner_user_id="owner-1",
        allowed_capabilities=frozenset({CAPABILITY}),
    )
    verifier = DelegationTokenVerifier(
        SECRET, Registry(identity), clock=lambda: NOW
    )
    issuer = DelegationTokenIssuer(SECRET, clock=lambda: NOW)
    token = issuer.issue(
        Principal("user-1", "org-1", frozenset({"viewer"})),
        identity,
        task_id="task-1",
        capabilities=(CAPABILITY,),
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
    return server, token, calls


def call_tool(server, token, **arguments):
    params = {
        "name": "governed_read",
        "arguments": {
            "database_id": "analytics",
            "sql": "SELECT amount FROM revenue",
            **arguments,
        },
    }
    if token is not None:
        params["arguments"]["delegation_token"] = token
    return server.handle(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params}
    )


def test_initialize_advertises_the_tool_capability():
    server, _, _ = build()

    response = server.handle(
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
    )

    assert response["result"]["capabilities"] == {"tools": {}}
    assert response["result"]["protocolVersion"]


def test_tools_list_exposes_only_the_governed_read_tool():
    server, _, _ = build()

    response = server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})

    tools = response["result"]["tools"]
    assert [tool["name"] for tool in tools] == ["governed_read"]
    assert tools[0]["inputSchema"]["required"] == [
        "delegation_token",
        "database_id",
        "sql",
    ]


def test_notifications_return_no_response():
    server, _, _ = build()

    assert (
        server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"})
        is None
    )


def test_unknown_method_is_a_json_rpc_error():
    server, _, _ = build()

    response = server.handle({"jsonrpc": "2.0", "id": 3, "method": "resources/list"})

    assert response["error"]["code"] == -32601


def test_tool_call_without_a_token_is_invalid_params():
    server, _, calls = build()

    response = call_tool(server, None)

    assert response["error"]["code"] == -32602
    assert calls == []


def test_tool_call_executes_through_the_governed_boundary():
    server, token, calls = build()

    response = call_tool(server, token)

    assert response["result"]["isError"] is False
    payload = json.loads(response["result"]["content"][0]["text"])
    assert payload["rows"] == [{"amount": "42.50"}]
    principal, context, database_id, plan = calls[0]
    assert principal.org_id == "org-1"
    assert principal.user_id == "user-1"
    assert context.agent_id == "agent-1"
    assert context.task_id == "task-1"
    assert database_id == "analytics"
    assert plan.sql == "SELECT amount FROM revenue"


def test_tool_call_denied_by_the_kernel_returns_a_safe_error():
    events = []

    def deny(principal, context, database_id, plan):
        raise PermissionError("tenant detail that must not leak")

    server, token, _ = build(execute=deny, audit_sink=events.append)

    response = call_tool(server, token)

    assert response["result"]["isError"] is True
    assert "tenant detail" not in response["result"]["content"][0]["text"]
    assert events and isinstance(events[0], AuditEvent)
    assert events[0].decision == "deny"
    assert events[0].agent_id == "agent-1"


def test_tool_call_with_an_invalid_token_is_denied():
    server, token, calls = build()

    response = call_tool(server, token[:-2] + "xx")

    assert response["result"]["isError"] is True
    assert calls == []


def test_tool_call_requires_supported_arguments():
    server, token, calls = build()

    response = call_tool(server, token, sql="")

    assert response["error"]["code"] == -32602
    assert calls == []
