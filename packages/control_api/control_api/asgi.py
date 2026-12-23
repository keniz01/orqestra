"""ASGI transport for the governed read control boundary."""

from __future__ import annotations

import io
import json
import asyncio
import logging
from collections.abc import Awaitable, Callable
from time import monotonic
from typing import Any
from urllib.parse import parse_qs

from .auth_flow import OidcSessionAuth
from .approvals import ApprovalInboxControl
from .directory import ScimUserService
from .mcp_endpoint import McpHttpEndpoint
from .schedules import ScheduleService
from .expert_sql import ExpertQueryControl
from .http import PrincipalResolver, WsgiGovernedReadApplication
from .observability import RequestMetrics, render_prometheus
from .session_auth import cookie_value, session_id_from_environ
from .service import GovernedReadControl

_LOGGER = logging.getLogger(__name__)

ASGIMessage = dict[str, Any]
Send = Callable[[ASGIMessage], Awaitable[None]]
Receive = Callable[[], Awaitable[ASGIMessage]]
ReadinessCheck = Callable[[], bool]


class AsgiGovernedReadApplication:
    """Expose health endpoints and bridge HTTP requests to the WSGI boundary."""

    def __init__(
        self,
        control: GovernedReadControl,
        principal_resolver: PrincipalResolver,
        *,
        approvals: ApprovalInboxControl | None = None,
        schedules: ScheduleService | None = None,
        expert_query: ExpertQueryControl | None = None,
        auth_service: OidcSessionAuth | None = None,
        scim: ScimUserService | None = None,
        mcp: McpHttpEndpoint | None = None,
        readiness_check: ReadinessCheck | None = None,
        shutdown_callback: Callable[[], None] | None = None,
        metrics: RequestMetrics | None = None,
        max_concurrent_requests: int = 32,
        max_body_bytes: int = 16_384,
        max_goal_chars: int = 2_000,
        metrics_enabled: bool = False,
    ) -> None:
        if max_concurrent_requests < 1:
            raise ValueError("max_concurrent_requests must be positive")
        self._metrics = metrics or RequestMetrics()
        self._metrics_enabled = metrics_enabled
        self._wsgi = WsgiGovernedReadApplication(
            control,
            principal_resolver,
            approvals=approvals,
            schedules=schedules,
            expert_query=expert_query,
            max_body_bytes=max_body_bytes,
            max_goal_chars=max_goal_chars,
            metrics=self._metrics,
        )
        self._readiness_check = readiness_check or (lambda: True)
        self._shutdown_callback = shutdown_callback
        self._auth_service = auth_service
        self._scim = scim
        self._mcp = mcp
        self._concurrency = asyncio.Semaphore(max_concurrent_requests)
        self._max_body_bytes = max_body_bytes

    async def __call__(
        self, scope: dict[str, Any], receive: Receive, send: Send
    ) -> None:
        scope_type = scope.get("type")
        if scope_type == "lifespan":
            await self._lifespan(receive, send)
            return
        if scope_type != "http":
            await self._send_json(send, 404, {"error": "Not found."})
            return

        path = str(scope.get("path", ""))
        if self._auth_service is not None and path in {
            "/auth/login",
            "/auth/callback",
            "/auth/logout",
        }:
            await self._auth_route(scope, receive, send, path)
            return
        if path == "/healthz":
            await self._send_json(send, 200, {"status": "ok"})
            return
        if path == "/readyz":
            try:
                ready = self._readiness_check()
            except Exception:
                ready = False
            self._metrics.record_readiness(ready)
            await self._send_json(
                send,
                200 if ready else 503,
                {"status": "ready" if ready else "not_ready"},
            )
            return
        if path == "/metrics":
            if not self._metrics_enabled:
                await self._send_json(send, 404, {"error": "Not found."})
                return
            await self._send_response(
                send,
                200,
                render_prometheus(self._metrics),
                content_type=b"text/plain; version=0.0.4; charset=utf-8",
            )
            return
        if path.startswith("/scim/v2/"):
            await self._scim_route(scope, receive, send, path)
            return
        if path == "/api/mcp":
            await self._mcp_route(scope, receive, send)
            return

        if self._concurrency.locked():
            await self._send_json(send, 503, {"error": "Service busy."})
            return
        await self._concurrency.acquire()
        try:
            environ = await _as_wsgi_environ(
                scope,
                receive,
                max_body_bytes=self._max_body_bytes,
            )
            response_status: str | None = None
            response_headers: list[tuple[str, str]] = []

            def start_response(
                status: str, headers: list[tuple[str, str]]
            ) -> None:
                nonlocal response_status, response_headers
                response_status = status
                response_headers = headers

            body = b"".join(
                await asyncio.to_thread(self._wsgi, environ, start_response)
            )
            if response_status is None:
                raise RuntimeError("WSGI application did not set a response status.")
            status_code = int(response_status.split(" ", 1)[0])
        except ValueError:
            await self._send_json(send, 400, {"error": "Invalid request."})
            return
        except Exception:
            await self._send_json(send, 500, {"error": "Request failed."})
            return
        finally:
            self._concurrency.release()

        await send(
            {
                "type": "http.response.start",
                "status": status_code,
                "headers": [
                    (name.lower().encode("latin-1"), value.encode("latin-1"))
                    for name, value in response_headers
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})

    async def _mcp_route(
        self,
        scope: dict[str, Any],
        receive: Receive,
        send: Send,
    ) -> None:
        mcp = self._mcp
        if mcp is None:
            await self._send_json(send, 404, {"error": "Not found."})
            return
        if str(scope.get("method", "")).upper() != "POST":
            await self._send_json(send, 405, {"error": "Method not allowed."})
            return
        started_at = monotonic()
        try:
            body = await _read_body(receive, max_body_bytes=self._max_body_bytes)
        except ValueError:
            self._metrics.record("mcp", 400, monotonic() - started_at)
            await self._send_json(send, 400, {"error": "Invalid request."})
            return
        status, payload = mcp.handle(
            authorization=_header(scope, "authorization"), body=body
        )
        self._metrics.record("mcp", status, monotonic() - started_at)
        if payload is None:
            await self._send_response(send, status, b"", content_type=None)
            return
        await self._send_response(
            send,
            status,
            json.dumps(payload, separators=(",", ":")).encode("utf-8"),
            headers=[(b"www-authenticate", b"Bearer")] if status == 401 else None,
        )

    async def _scim_route(
        self,
        scope: dict[str, Any],
        receive: Receive,
        send: Send,
        path: str,
    ) -> None:
        scim = self._scim
        if scim is None:
            await self._send_json(send, 404, {"error": "Not found."})
            return
        try:
            body = await _read_body(receive, max_body_bytes=self._max_body_bytes)
        except ValueError:
            await self._send_json(send, 400, {"error": "Invalid request."})
            return
        result = scim.handle(
            authorization=_header(scope, "authorization"),
            method=str(scope.get("method", "GET")).upper(),
            path=path,
            query=_query_values(scope),
            body=body,
        )
        payload = b""
        if result.payload is not None:
            payload = json.dumps(
                result.payload, separators=(",", ":")
            ).encode("utf-8")
        await self._send_response(
            send,
            result.status,
            payload,
            content_type=(
                b"application/scim+json" if result.payload is not None else None
            ),
        )

    async def _auth_route(
        self,
        scope: dict[str, Any],
        receive: Receive,
        send: Send,
        path: str,
    ) -> None:
        auth_service = self._auth_service
        if auth_service is None:
            await self._send_json(send, 404, {"error": "Not found."})
            return
        method = str(scope.get("method", "GET")).upper()
        if path == "/auth/login" and method == "GET":
            tenant_id = _query_values(scope).get("tenant")
            try:
                authorization = auth_service.begin(tenant_id)
            except (PermissionError, ValueError) as exc:
                _LOGGER.warning(
                    "oidc_login_rejected failure=%s", type(exc).__name__
                )
                await self._send_json(send, 400, {"error": "Unknown tenant."})
                return
            await self._send_redirect(
                send,
                authorization.url,
                headers=[(b"set-cookie", auth_service.state_cookie_header(authorization.state).encode())],
            )
            return
        if path == "/auth/callback" and method == "GET":
            query = _query_values(scope)
            state = query.get("state")
            code = query.get("code")
            state_cookie = cookie_value(
                _header(scope, "cookie") or "",
                auth_service.state_cookie_name,
            )
            if not state or not code:
                await self._send_json(send, 400, {"error": "Invalid authentication callback."})
                return
            try:
                callback_url = auth_service.client.redirect_uri
                separator = "&" if "?" in callback_url else "?"
                session_id, record = auth_service.complete(
                    callback_url + separator + str(scope.get("query_string", b"",).decode("latin-1")),
                    state=state,
                    state_cookie=state_cookie,
                )
            except (PermissionError, ValueError, RuntimeError) as exc:
                _LOGGER.warning(
                    "oidc_callback_rejected failure=%s detail=%s",
                    type(exc).__name__,
                    exc,
                )
                await self._send_json(send, 400, {"error": "Authentication failed."})
                return
            session_cookie, csrf_cookie = auth_service.session_headers(
                session_id,
                record,
            )
            await self._send_redirect(
                send,
                auth_service.configuration.post_login_path,
                headers=[
                    (b"set-cookie", session_cookie.encode()),
                    (b"set-cookie", csrf_cookie.encode()),
                    (b"set-cookie", auth_service.clear_state_cookie_header().encode()),
                ],
            )
            return
        if path == "/auth/logout" and method == "POST":
            environ = await _as_wsgi_environ(
                scope,
                receive,
                max_body_bytes=self._max_body_bytes,
            )
            try:
                auth_service.session_resolver.resolve(environ)
            except PermissionError:
                await self._send_json(send, 403, {"error": "Request not authorized."})
                return
            auth_service.logout(session_id_from_environ(environ, auth_service.security))
            session_cookie, csrf_cookie = auth_service.clear_session_headers()
            await self._send_response(
                send,
                204,
                b"",
                headers=[
                    (b"set-cookie", session_cookie.encode()),
                    (b"set-cookie", csrf_cookie.encode()),
                ],
            )
            return
        await self._send_json(send, 404, {"error": "Not found."})

    async def _lifespan(self, receive: Receive, send: Send) -> None:
        while True:
            message = await receive()
            if message["type"] == "lifespan.startup":
                await send({"type": "lifespan.startup.complete"})
            elif message["type"] == "lifespan.shutdown":
                if self._shutdown_callback is not None:
                    await asyncio.to_thread(self._shutdown_callback)
                await send({"type": "lifespan.shutdown.complete"})
                return

    @staticmethod
    async def _send_json(send: Send, status: int, payload: dict[str, object]) -> None:
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        await AsgiGovernedReadApplication._send_response(send, status, body)

    @staticmethod
    async def _send_redirect(
        send: Send,
        location: str,
        *,
        headers: list[tuple[bytes, bytes]] | None = None,
    ) -> None:
        await AsgiGovernedReadApplication._send_response(
            send,
            302,
            b"",
            headers=[(b"location", location.encode("latin-1")), *(headers or [])],
        )

    @staticmethod
    async def _send_response(
        send: Send,
        status: int,
        body: bytes,
        *,
        headers: list[tuple[bytes, bytes]] | None = None,
        content_type: bytes | None = b"application/json",
    ) -> None:
        response_headers = list(headers or [])
        if content_type is not None:
            response_headers.append((b"content-type", content_type))
        response_headers.extend(
            [
                (b"content-length", str(len(body)).encode("ascii")),
                (b"cache-control", b"no-store"),
            ]
        )
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": response_headers,
            }
        )
        await send({"type": "http.response.body", "body": body})


async def _read_body(receive: Receive, *, max_body_bytes: int) -> bytes:
    body = bytearray()
    while True:
        message = await receive()
        if message.get("type") != "http.request":
            raise ValueError("Invalid request stream.")
        chunk = message.get("body", b"")
        if not isinstance(chunk, bytes):
            raise ValueError("Invalid request body.")
        body.extend(chunk)
        if len(body) > max_body_bytes:
            raise ValueError("Request body is too large.")
        if not message.get("more_body", False):
            return bytes(body)


async def _as_wsgi_environ(
    scope: dict[str, Any],
    receive: Receive,
    *,
    max_body_bytes: int = 16_384,
) -> dict[str, object]:
    body = await _read_body(receive, max_body_bytes=max_body_bytes)

    environ: dict[str, object] = {
        "REQUEST_METHOD": str(scope.get("method", "GET")),
        "PATH_INFO": str(scope.get("path", "")),
        "QUERY_STRING": str(scope.get("query_string", b"").decode("latin-1")),
        "CONTENT_LENGTH": str(len(body)),
        "wsgi.input": io.BytesIO(body),
    }
    for name, value in scope.get("headers", []):
        header_name = name.decode("latin-1").upper().replace("-", "_")
        decoded = value.decode("latin-1")
        if header_name == "CONTENT_LENGTH":
            environ["CONTENT_LENGTH"] = decoded
        elif header_name == "CONTENT_TYPE":
            environ["CONTENT_TYPE"] = decoded
        else:
            environ[f"HTTP_{header_name}"] = decoded
    return environ


def _header(scope: dict[str, Any], name: str) -> str | None:
    target = name.lower().encode("latin-1")
    for key, value in scope.get("headers", []):
        if key.lower() == target:
            return value.decode("latin-1")
    return None


def _query_values(scope: dict[str, Any]) -> dict[str, str]:
    raw = scope.get("query_string", b"")
    if not isinstance(raw, bytes):
        return {}
    return {
        key: values[-1]
        for key, values in parse_qs(raw.decode("latin-1"), keep_blank_values=True).items()
        if values
    }
