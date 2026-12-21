"""HTTP hosting for the MCP governed-read tool surface."""

from __future__ import annotations

import json
from collections.abc import Mapping

from execution_kernel import (
    GOVERNED_READ_CAPABILITY,
    DelegationDenied,
    DelegationTokenError,
    DelegationTokenVerifier,
    McpGovernedReadServer,
)


class McpHttpEndpoint:
    """Authenticate the transport bearer token and dispatch one JSON-RPC message."""

    def __init__(
        self,
        server: McpGovernedReadServer,
        verifier: DelegationTokenVerifier,
        *,
        capability: str = GOVERNED_READ_CAPABILITY,
    ) -> None:
        self._server = server
        self._verifier = verifier
        self._capability = capability

    def handle(
        self, *, authorization: str | None, body: bytes
    ) -> tuple[int, dict[str, object] | None]:
        token = _bearer_token(authorization)
        if token is None:
            return _unauthorized()
        try:
            self._verifier.verify(token, capability=self._capability)
        except (DelegationTokenError, DelegationDenied):
            return _unauthorized()
        try:
            message = json.loads(body or b"null")
        except (TypeError, ValueError):
            return 400, _error(None, -32700, "Parse error.")
        if not isinstance(message, Mapping):
            return 400, _error(None, -32600, "Invalid request.")
        result = self._server.handle(message)
        if result is None:
            return 204, None
        return 200, result


def _bearer_token(authorization: str | None) -> str | None:
    if not isinstance(authorization, str) or not authorization.startswith(
        "Bearer "
    ):
        return None
    token = authorization[len("Bearer ") :].strip()
    return token or None


def _unauthorized() -> tuple[int, dict[str, object]]:
    return 401, _error(None, -32001, "Unauthorized.")


def _error(
    request_id: object, code: int, message: str
) -> dict[str, object]:
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}
