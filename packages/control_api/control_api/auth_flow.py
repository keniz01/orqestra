"""OIDC authorization-code flow backed by opaque Redis sessions."""

from __future__ import annotations

import logging
import secrets
from dataclasses import dataclass

from .directory import SessionRevocations
from .oidc_client import AuthlibOidcClient, AuthorizationRequest, OidcStateStore
from .session_auth import (
    SessionPrincipalResolver,
    SessionSecurityConfiguration,
    clear_session_cookie_headers,
    session_cookie_headers,
)
from .session_store import OpaqueSessionStore

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class AuthFlowConfiguration:
    session_ttl_seconds: int = 3_600
    state_ttl_seconds: int = 300
    post_login_path: str = "/"


class OidcSessionAuth:
    """Coordinate Authlib, single-use OIDC state, and server-side sessions."""

    def __init__(
        self,
        client: AuthlibOidcClient,
        sessions: OpaqueSessionStore,
        security: SessionSecurityConfiguration,
        *,
        configuration: AuthFlowConfiguration | None = None,
        revocations: SessionRevocations | None = None,
    ) -> None:
        self.client = client
        self.sessions = sessions
        self.security = security
        self.configuration = configuration or AuthFlowConfiguration()
        if self.configuration.session_ttl_seconds < 1:
            raise ValueError("session_ttl_seconds must be positive")
        if self.configuration.state_ttl_seconds < 1:
            raise ValueError("state_ttl_seconds must be positive")
        self.state = OidcStateStore(
            sessions.backend,
            ttl_seconds=self.configuration.state_ttl_seconds,
        )
        self.session_resolver = SessionPrincipalResolver(
            sessions, security, revocations=revocations
        )
        self.state_cookie_name = (
            "__Host-orqestra_oidc_state"
            if security.secure_cookies
            else "orqestra_oidc_state"
        )

    def begin(self, tenant_id: str | None = None) -> AuthorizationRequest:
        if tenant_id is None:
            return self.client.begin(self.state)
        return self.client.begin(self.state, tenant_id=tenant_id)

    def complete(
        self,
        callback_url: str,
        *,
        state: str,
        state_cookie: str | None,
    ) -> tuple[str, dict[str, object]]:
        if (
            not isinstance(state_cookie, str)
            or not state_cookie
            or not secrets.compare_digest(state, state_cookie)
        ):
            _LOGGER.warning(
                "oidc_state_cookie_rejected present=%s matches=%s",
                isinstance(state_cookie, str) and bool(state_cookie),
                isinstance(state_cookie, str)
                and bool(state_cookie)
                and secrets.compare_digest(state, state_cookie),
            )
            raise PermissionError("OIDC state is invalid or expired.")
        principal, access_token = self.client.complete(
            callback_url,
            state=state,
            state_store=self.state,
        )
        return self.sessions.create(principal, access_token=access_token)

    def logout(self, session_id: str | None) -> None:
        self.sessions.revoke(session_id)

    def session_headers(
        self,
        session_id: str,
        record: dict[str, object],
    ) -> tuple[str, str]:
        return session_cookie_headers(
            session_id,
            record,
            self.security,
            max_age=self.configuration.session_ttl_seconds,
        )

    def clear_session_headers(self) -> tuple[str, str]:
        return clear_session_cookie_headers(self.security)

    def state_cookie_header(self, state: str) -> str:
        secure = "; Secure" if self.security.secure_cookies else ""
        return (
            f"{self.state_cookie_name}={state}; Path=/; Max-Age="
            f"{self.configuration.state_ttl_seconds}; HttpOnly; SameSite=Lax{secure}"
        )

    def clear_state_cookie_header(self) -> str:
        secure = "; Secure" if self.security.secure_cookies else ""
        return f"{self.state_cookie_name}=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax{secure}"
