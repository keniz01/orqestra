"""Read-only HTTP JSON API connector built on the standard library."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping
from typing import Any, Protocol
from urllib import error, request as urllib_request
from urllib.parse import urlsplit

from .contracts import BoundExecutionRequest, CancellationToken
from .security import SecretResolver


MAX_PATH_LENGTH = 2_048
_ALLOWED_SCHEMES = frozenset({"http", "https"})
_FORBIDDEN_PATH_CHARS = frozenset("\r\n\t \\#")


class HttpTransport(Protocol):
    """Server-owned HTTP transport boundary (testable without the network)."""

    def get(
        self,
        url: str,
        *,
        headers: Mapping[str, str],
        timeout: float,
        max_bytes: int,
    ) -> tuple[int, bytes]:
        ...


class AsyncHttpApiConnector:
    """Execute one read-only GET against the server-bound HTTP target."""

    def __init__(
        self,
        *,
        connector_id: str = "http",
        timeout_seconds: float = 15.0,
        transport: HttpTransport | None = None,
        secret_resolver: SecretResolver | None = None,
    ) -> None:
        if not connector_id.strip():
            raise ValueError("connector_id must not be empty")
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        self.connector_id = connector_id.strip()
        self._timeout_seconds = timeout_seconds
        self._transport = transport or _UrllibTransport()
        self._secret_resolver = secret_resolver

    async def execute(
        self,
        request: BoundExecutionRequest,
        cancellation: CancellationToken,
    ) -> tuple[Mapping[str, Any], ...]:
        cancellation.raise_if_cancelled()
        url = bound_url(request.binding.target, request.request.statement)
        headers = {"Accept": "application/json"}
        if self._secret_resolver is not None:
            credentials = await self._secret_resolver.resolve(
                request.binding.secret_ref
            )
            token = _bearer_token(credentials)
            if token:
                headers["Authorization"] = f"Bearer {token}"
        status, body = await asyncio.to_thread(
            self._transport.get,
            url,
            headers=headers,
            timeout=self._timeout_seconds,
            max_bytes=request.request.max_result_bytes,
        )
        cancellation.raise_if_cancelled()
        if not 200 <= status < 300:
            raise RuntimeError(f"HTTP connector returned status {status}.")
        return _rows_from_json(body)


def bound_url(target: str, statement: str) -> str:
    """Join a validated read path onto the server-owned target origin."""

    parsed = urlsplit(target)
    if parsed.scheme not in _ALLOWED_SCHEMES or not parsed.hostname:
        raise PermissionError("HTTP connector target must be an http(s) URL.")
    if parsed.username is not None or parsed.password is not None:
        raise PermissionError("HTTP connector target must not contain credentials.")
    path = _validated_path(statement)
    url = target.rstrip("/") + path
    final = urlsplit(url)
    try:
        same_port = final.port == parsed.port
    except ValueError:
        same_port = False
    if (
        final.scheme != parsed.scheme
        or final.hostname != parsed.hostname
        or not same_port
        or final.username is not None
        or final.password is not None
    ):
        raise PermissionError("HTTP request escaped the bound target.")
    return url


def _validated_path(statement: str) -> str:
    if not isinstance(statement, str) or not statement.strip():
        raise ValueError("statement must be a non-empty string")
    path = statement.strip()
    if len(path) > MAX_PATH_LENGTH:
        raise PermissionError("HTTP read path exceeds the maximum length.")
    if not path.startswith("/") or path.startswith("//"):
        raise PermissionError("HTTP read path must be relative to the bound target.")
    if "://" in path or _FORBIDDEN_PATH_CHARS & set(path):
        raise PermissionError("HTTP read path contains forbidden characters.")
    route = path.split("?", 1)[0]
    if any(segment in {".", ".."} for segment in route.split("/")):
        raise PermissionError("HTTP read path must not traverse directories.")
    return path


def _bearer_token(credentials: Mapping[str, str]) -> str:
    if any(key != "bearer_token" for key in credentials):
        raise ValueError("HTTP connector secret contains an unsupported field.")
    token = credentials.get("bearer_token", "")
    if not token:
        return ""
    if token != token.strip() or "\r" in token or "\n" in token:
        raise ValueError("bearer_token contains invalid characters.")
    return token


def _rows_from_json(body: bytes) -> tuple[Mapping[str, Any], ...]:
    try:
        payload = json.loads(body)
    except (TypeError, ValueError) as exc:
        raise RuntimeError("HTTP connector response is not valid JSON.") from exc
    if isinstance(payload, Mapping):
        return (dict(payload),)
    if isinstance(payload, list) and all(
        isinstance(item, Mapping) for item in payload
    ):
        return tuple(dict(item) for item in payload)
    raise RuntimeError(
        "HTTP connector response must be a JSON object or a list of objects."
    )


class _NoRedirect(urllib_request.HTTPRedirectHandler):
    """Refuse redirects so a response cannot escape the bound origin."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None


class _UrllibTransport:
    def get(
        self,
        url: str,
        *,
        headers: Mapping[str, str],
        timeout: float,
        max_bytes: int,
    ) -> tuple[int, bytes]:
        opener = urllib_request.build_opener(_NoRedirect)
        http_request = urllib_request.Request(
            url, headers=dict(headers), method="GET"
        )
        try:
            with opener.open(http_request, timeout=timeout) as response:
                status = response.status
                body = response.read(max_bytes + 1)
        except error.HTTPError as exc:
            return exc.code, b""
        except (error.URLError, TimeoutError, OSError) as exc:
            raise RuntimeError("HTTP connector request failed.") from exc
        if len(body) > max_bytes:
            raise RuntimeError("HTTP connector response exceeds the result budget.")
        return status, body
