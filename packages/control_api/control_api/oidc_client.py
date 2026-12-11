"""Authlib-based OIDC authorization-code client."""

from __future__ import annotations

import json
import os
import secrets
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from execution_kernel import Principal

from .session_store import SessionBackend


@dataclass(frozen=True, slots=True)
class OidcClientConfiguration:
    """Server-owned OIDC client settings."""

    issuer: str
    client_id: str
    client_secret: str
    redirect_uri: str
    scope: str = "openid profile email"
    tenant_claim: str = "https://app.secure-db-access-gateway.org/tenant_id"
    roles_claim: str = "https://app.read-only-database-explorer.org/roles"

    @classmethod
    def from_environment(cls) -> OidcClientConfiguration:
        configuration = cls(
            issuer=_required_setting("ORQESTRA_OIDC_ISSUER"),
            client_id=_required_setting("ORQESTRA_OIDC_CLIENT_ID"),
            client_secret=_required_setting("ORQESTRA_OIDC_CLIENT_SECRET"),
            redirect_uri=_required_setting("ORQESTRA_OIDC_REDIRECT_URI"),
            scope=_read_setting("ORQESTRA_OIDC_SCOPE") or "openid profile email",
            tenant_claim=(
                _read_setting("ORQESTRA_OIDC_TENANT_CLAIM")
                or cls.tenant_claim
            ),
            roles_claim=(
                _read_setting("ORQESTRA_OIDC_ROLES_CLAIM")
                or cls.roles_claim
            ),
        )
        if _read_setting("ORQESTRA_ENVIRONMENT").lower() in {"prod", "production"}:
            _validate_production_urls(configuration)
        return configuration


@dataclass(frozen=True, slots=True)
class AuthorizationRequest:
    url: str
    state: str
    nonce: str


class OidcStateStore:
    """Single-use Redis state and nonce storage for the authorization flow."""

    def __init__(
        self,
        backend: SessionBackend,
        *,
        ttl_seconds: int = 300,
        key_prefix: str = "orqestra:oidc-state:",
    ) -> None:
        if ttl_seconds < 1:
            raise ValueError("ttl_seconds must be positive")
        self._backend = backend
        self._ttl_seconds = ttl_seconds
        self._key_prefix = key_prefix

    def put(self, state: str, nonce: str) -> None:
        if not state or not nonce:
            raise ValueError("state and nonce must not be empty")
        self._backend.setex(
            f"{self._key_prefix}{state}",
            self._ttl_seconds,
            json.dumps({"nonce": nonce}, separators=(",", ":")),
        )

    def consume(self, state: str | None) -> str | None:
        if not state or len(state) > 256:
            return None
        key = f"{self._key_prefix}{state}"
        raw = self._backend.getdel(key)
        if raw is None:
            return None
        try:
            value = json.loads(raw)
        except (TypeError, ValueError):
            return None
        nonce = value.get("nonce") if isinstance(value, Mapping) else None
        return nonce if isinstance(nonce, str) and nonce else None


class AuthlibOidcClient:
    """Use Authlib for discovery, authorization-code exchange, and OIDC claims."""

    def __init__(
        self,
        configuration: OidcClientConfiguration,
        *,
        session_factory: Callable[..., Any] | None = None,
    ) -> None:
        self._configuration = configuration
        self._session_factory = session_factory
        self._metadata: Mapping[str, Any] | None = None

    @property
    def redirect_uri(self) -> str:
        return self._configuration.redirect_uri

    def begin(self, state_store: OidcStateStore) -> AuthorizationRequest:
        state = secrets.token_urlsafe(32)
        nonce = secrets.token_urlsafe(32)
        state_store.put(state, nonce)
        client = self._session({})
        metadata = self._server_metadata(client)
        url, _ = client.create_authorization_url(
            metadata["authorization_endpoint"],
            state=state,
            nonce=nonce,
        )
        return AuthorizationRequest(url=url, state=state, nonce=nonce)

    def complete(
        self,
        callback_url: str,
        *,
        state: str,
        state_store: OidcStateStore,
    ) -> tuple[Principal, str]:
        nonce = state_store.consume(state)
        if nonce is None:
            raise PermissionError("OIDC state is invalid or expired.")
        client = self._session({})
        metadata = self._server_metadata(client)
        token = client.fetch_token(
            metadata["token_endpoint"],
            authorization_response=callback_url,
            state=state,
        )
        client = self._session(metadata)
        claims = client.parse_id_token(token, nonce=nonce)
        if not isinstance(claims, Mapping):
            raise PermissionError("OIDC identity claims are invalid.")
        principal = _principal_from_claims(claims, self._configuration)
        if principal is None:
            raise PermissionError("OIDC identity is missing required claims.")
        access_token = token.get("access_token")
        if not isinstance(access_token, str) or not access_token:
            raise PermissionError("OIDC access token is missing.")
        return principal, access_token

    def _session(self, metadata: Mapping[str, Any]) -> Any:
        factory = self._session_factory or _default_session_factory
        return factory(
            self._configuration.client_id,
            self._configuration.client_secret,
            scope=self._configuration.scope,
            redirect_uri=self._configuration.redirect_uri,
            server_metadata=metadata,
        )

    def _server_metadata(self, client: Any) -> Mapping[str, Any]:
        if self._metadata is None:
            response = client.request(
                "GET",
                self._configuration.issuer.rstrip("/")
                + "/.well-known/openid-configuration",
                withhold_token=True,
            )
            response.raise_for_status()
            metadata = response.json()
            if not isinstance(metadata, Mapping):
                raise RuntimeError("OIDC discovery response is malformed.")
            for name in ("authorization_endpoint", "token_endpoint"):
                if not isinstance(metadata.get(name), str) or not metadata[name]:
                    raise RuntimeError(f"OIDC discovery lacks {name}.")
            self._metadata = metadata
        return self._metadata


def _default_session_factory(*args: Any, **kwargs: Any) -> Any:
    try:
        from authlib.integrations.base_client import OpenIDMixin
        from authlib.integrations.requests_client import OAuth2Session
    except ImportError as exc:
        raise RuntimeError("Authlib is required for OIDC authorization.") from exc

    server_metadata = kwargs.pop("server_metadata", {})

    class AuthlibOpenIDSession(OpenIDMixin, OAuth2Session):
        def __init__(self, *session_args: Any, **session_kwargs: Any) -> None:
            super().__init__(*session_args, **session_kwargs)
            self.server_metadata = dict(server_metadata)

        def load_server_metadata(self) -> Mapping[str, Any]:
            return self.server_metadata

        def _get_session(self) -> AuthlibOpenIDSession:
            return self

    return AuthlibOpenIDSession(*args, **kwargs)


def _principal_from_claims(
    claims: Mapping[str, Any],
    configuration: OidcClientConfiguration,
) -> Principal | None:
    user_id = claims.get("sub")
    org_id = _claim_value(claims, configuration.tenant_claim)
    if not all(isinstance(value, str) and value.strip() for value in (user_id, org_id)):
        return None
    roles = claims.get("roles") or _claim_value(claims, configuration.roles_claim) or []
    if isinstance(roles, str):
        roles = [roles]
    if not isinstance(roles, (list, tuple, set, frozenset)):
        return None
    normalized_roles = frozenset(
        role.strip().lower()
        for role in roles
        if isinstance(role, str) and role.strip()
    )
    attributes = {
        str(key): value
        for key, value in claims.items()
        if key not in {"sub", "roles", configuration.tenant_claim, configuration.roles_claim}
    }
    return Principal(
        user_id=user_id,
        org_id=org_id,
        roles=normalized_roles,
        attributes=attributes,
    )


def _claim_value(claims: Mapping[str, Any], claim_name: str) -> Any:
    """Read direct claims and providers that serialize dotted names as objects."""
    if claim_name in claims:
        return claims[claim_name]
    value: Any = claims
    for segment in claim_name.split("."):
        if not isinstance(value, Mapping) or segment not in value:
            return None
        value = value[segment]
    return value


def _required_setting(name: str) -> str:
    value = _read_setting(name)
    if not value:
        raise ValueError(f"{name} is required.")
    return value


def _read_setting(name: str) -> str:
    value = os.getenv(name)
    if value is not None and value.strip():
        return value.strip()
    file_name = os.getenv(f"{name}_FILE")
    if file_name:
        with open(file_name, encoding="utf-8") as secret_file:
            return secret_file.read().strip()
    return ""


def _validate_production_urls(configuration: OidcClientConfiguration) -> None:
    for name, value in (
        ("ORQESTRA_OIDC_ISSUER", configuration.issuer),
        ("ORQESTRA_OIDC_REDIRECT_URI", configuration.redirect_uri),
    ):
        parsed = urlparse(value)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
        ):
            raise ValueError(f"{name} must use an HTTPS URL in production.")
