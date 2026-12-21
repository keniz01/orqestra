"""Transport-neutral MCP tool surface over governed capabilities.

The server speaks the MCP JSON-RPC message shapes (initialize, tools/list,
tools/call) as plain mappings; hosting over stdio or HTTP is an operator
choice. Every tool call must present a verified delegation token, and the
result comes back from the governed execution kernel, never from a direct
database session.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from typing import Any

from .contracts import (
    AuditEvent,
    DelegationContext,
    Principal,
    QueryPlan,
    QueryResult,
)
from .delegation import (
    DelegationClaims,
    DelegationDenied,
    DelegationTokenError,
    DelegationTokenVerifier,
)

_PROTOCOL_VERSION = "2025-06-18"
GOVERNED_READ_CAPABILITY = "data.execute_read_query"
_TOOL_NAME = "governed_read"
_MAX_SQL_CHARS = 20_000
_MAX_PARAMS = 100

Executor = Callable[
    [Principal, DelegationContext, str, QueryPlan], QueryResult
]
PrincipalFactory = Callable[[DelegationClaims], Principal]
AuditSink = Callable[[AuditEvent], None]


def _default_principal(claims: DelegationClaims) -> Principal:
    return Principal(
        user_id=claims.issuer_user_id,
        org_id=claims.org_id,
        roles=frozenset(),
    )


def _safe_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, default=str)


class McpGovernedReadServer:
    """Map MCP tool calls onto the governed read capability."""

    def __init__(
        self,
        *,
        verifier: DelegationTokenVerifier,
        execute: Executor,
        principal_for: PrincipalFactory | None = None,
        audit_sink: AuditSink | None = None,
        max_sql_chars: int = _MAX_SQL_CHARS,
    ) -> None:
        if max_sql_chars < 1:
            raise ValueError("max_sql_chars must be positive")
        self._verifier = verifier
        self._execute = execute
        self._principal_for = principal_for or _default_principal
        self._audit_sink = audit_sink
        self._max_sql_chars = max_sql_chars

    def handle(self, message: Mapping[str, Any]) -> dict[str, Any] | None:
        """Handle one JSON-RPC message; return ``None`` for notifications."""

        if not isinstance(message, Mapping):
            return _error(None, -32600, "Invalid request.")
        method = message.get("method")
        request_id = message.get("id")
        if request_id is None and isinstance(method, str) and method.startswith(
            "notifications/"
        ):
            return None
        if method == "initialize":
            result: dict[str, Any] = {
                "protocolVersion": _PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "orqestra-governed-read", "version": "1.0.0"},
            }
        elif method == "tools/list":
            result = {"tools": [self._tool()]}
        elif method == "tools/call":
            return self._call_tool(request_id, message.get("params"))
        else:
            return _error(request_id, -32601, "Method not found.")
        return {"jsonrpc": "2.0", "id": request_id, "result": result}

    def _tool(self) -> dict[str, Any]:
        return {
            "name": _TOOL_NAME,
            "description": (
                "Execute a governed, read-only query through tenant policy, "
                "budgets, and audit controls."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "delegation_token": {
                        "type": "string",
                        "description": "Signed delegation token for this task.",
                    },
                    "database_id": {"type": "string"},
                    "sql": {"type": "string"},
                    "params": {"type": "object"},
                },
                "required": ["delegation_token", "database_id", "sql"],
                "additionalProperties": False,
            },
        }

    def _call_tool(self, request_id: Any, params: Any) -> dict[str, Any]:
        if not isinstance(params, Mapping) or params.get("name") != _TOOL_NAME:
            return _error(request_id, -32602, "Invalid params.")
        arguments = params.get("arguments")
        if not isinstance(arguments, Mapping):
            return _error(request_id, -32602, "Invalid params.")
        token = arguments.get("delegation_token")
        database_id = arguments.get("database_id")
        sql = arguments.get("sql")
        query_params = arguments.get("params", {})
        if (
            not isinstance(token, str)
            or not token
            or not isinstance(database_id, str)
            or not database_id.strip()
            or not isinstance(sql, str)
            or not sql.strip()
            or len(sql) > self._max_sql_chars
            or not isinstance(query_params, Mapping)
            or len(query_params) > _MAX_PARAMS
        ):
            return _error(request_id, -32602, "Invalid params.")
        try:
            verified = self._verifier.verify_with_claims(
                token, capability=GOVERNED_READ_CAPABILITY
            )
        except (DelegationTokenError, DelegationDenied):
            return _tool_error(request_id, "Request denied.")
        principal = self._principal_for(verified.claims)
        try:
            result = self._execute(
                principal,
                verified.context,
                database_id.strip(),
                QueryPlan(sql=sql, params=dict(query_params)),
            )
        except PermissionError:
            self._audit(
                verified.claims,
                database_id,
                decision="deny",
                reason="Governed execution denied the request.",
            )
            return _tool_error(request_id, "Request denied.")
        except Exception:
            self._audit(
                verified.claims,
                database_id,
                decision="deny",
                reason="Governed execution failed.",
            )
            return _tool_error(request_id, "Request failed.")
        self._audit(
            verified.claims,
            database_id,
            decision="allow",
            reason="Governed read executed.",
        )
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "result": {
                "content": [
                    {
                        "type": "text",
                        "text": _safe_json(
                            {
                                "rows": [dict(row) for row in result.rows],
                                "truncated": result.truncated,
                                "result_bytes": result.result_bytes,
                            }
                        ),
                    }
                ],
                "isError": False,
            },
        }

    def _audit(
        self,
        claims: DelegationClaims,
        database_id: str,
        *,
        decision: str,
        reason: str,
    ) -> None:
        if self._audit_sink is None:
            return
        self._audit_sink(
            AuditEvent(
                event_type="delegation_decision",
                user_id=claims.issuer_user_id,
                org_id=claims.org_id,
                capability=GOVERNED_READ_CAPABILITY,
                database_id=database_id.strip() or "unknown",
                decision=decision,
                reason=reason,
                task_id=claims.task_id,
                agent_id=claims.agent_id,
            )
        )


def _error(request_id: Any, code: int, message: str) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "error": {"code": code, "message": message},
    }


def _tool_error(request_id: Any, message: str) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "result": {
            "content": [{"type": "text", "text": message}],
            "isError": True,
        },
    }
