"""OIDC bearer-token validation and trusted principal construction."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol

import jwt
from jwt import PyJWKClient
from jwt.exceptions import PyJWTError

from execution_kernel import Principal


DEFAULT_TENANT_CLAIM = "https://app.secure-db-access-gateway.org/tenant_id"
DEFAULT_ROLES_CLAIM = "https://app.read-only-database-explorer.org/roles"


class SigningKeyClient(Protocol):
    """Resolve the signing key for a JWT from the configured OIDC JWKS."""

    def get_signing_key_from_jwt(self, token: str) -> Any:
        """Return an object with the public key in its ``key`` attribute."""


@dataclass(frozen=True, slots=True)
class OidcConfiguration:
    """Validated configuration for one OIDC issuer and audience."""

    issuer: str
    audience: str
    jwks_url: str
    tenant_claim: str = DEFAULT_TENANT_CLAIM
    roles_claim: str = DEFAULT_ROLES_CLAIM

    def __post_init__(self) -> None:
        for field_name in (
            "issuer",
            "audience",
            "jwks_url",
            "tenant_claim",
            "roles_claim",
        ):
            value = getattr(self, field_name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{field_name} must be a non-empty string")

    @property
    def issuer_url(self) -> str:
        return self.issuer.rstrip("/") + "/"

    @classmethod
    def from_environment(cls) -> OidcConfiguration:
        """Load production configuration without accepting request metadata."""

        issuer = _read_setting("ORQESTRA_OIDC_ISSUER")
        audience = _read_setting("ORQESTRA_OIDC_AUDIENCE")
        jwks_url = _read_setting("ORQESTRA_OIDC_JWKS_URL")
        if not issuer or not audience or not jwks_url:
            raise ValueError(
                "ORQESTRA_OIDC_ISSUER, ORQESTRA_OIDC_AUDIENCE, and "
                "ORQESTRA_OIDC_JWKS_URL are required."
            )
        return cls(
            issuer=issuer,
            audience=audience,
            jwks_url=jwks_url,
            tenant_claim=_read_setting("ORQESTRA_OIDC_TENANT_CLAIM") or DEFAULT_TENANT_CLAIM,
            roles_claim=_read_setting("ORQESTRA_OIDC_ROLES_CLAIM") or DEFAULT_ROLES_CLAIM,
        )


class OidcPrincipalResolver:
    """Resolve a principal only from a server-validated OIDC access token."""

    def __init__(
        self,
        configuration: OidcConfiguration,
        *,
        jwks_client: SigningKeyClient | None = None,
        leeway_seconds: int = 2,
    ) -> None:
        if leeway_seconds < 0:
            raise ValueError("leeway_seconds must not be negative")
        self._configuration = configuration
        self._jwks_client = jwks_client or PyJWKClient(configuration.jwks_url, cache_keys=True)
        self._leeway_seconds = leeway_seconds

    def resolve(self, environ: dict[str, object]) -> Principal:
        """Validate the bearer token and map its claims to the trusted contract."""

        token = _extract_bearer_token(environ.get("HTTP_AUTHORIZATION"))
        if token is None:
            raise PermissionError("Authentication required.")

        try:
            signing_key = self._jwks_client.get_signing_key_from_jwt(token)
            claims = jwt.decode(
                token,
                key=signing_key.key,
                algorithms=["RS256"],
                audience=self._configuration.audience,
                issuer=self._configuration.issuer_url,
                leeway=self._leeway_seconds,
                options={"require": ["exp", "iss", "aud", "sub"]},
            )
        except (PyJWTError, TypeError, ValueError) as exc:
            raise PermissionError("Authentication required.") from exc

        principal = _principal_from_claims(claims, self._configuration)
        if principal is None:
            raise PermissionError("Authentication required.")
        return principal


def _extract_bearer_token(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    scheme, separator, token = value.partition(" ")
    if separator != " " or scheme.lower() != "bearer" or not token or " " in token:
        return None
    return token


def _read_setting(name: str) -> str:
    value = os.getenv(name)
    if value is not None and value.strip():
        return value.strip()
    file_name = os.getenv(f"{name}_FILE")
    if file_name:
        from pathlib import Path

        return Path(file_name).read_text(encoding="utf-8").strip()
    return ""


def _principal_from_claims(
    claims: Mapping[str, Any],
    configuration: OidcConfiguration,
) -> Principal | None:
    user_id = claims.get("sub")
    org_id = claims.get(configuration.tenant_claim)
    if not all(isinstance(value, str) and value.strip() for value in (user_id, org_id)):
        return None

    roles = claims.get("roles") or claims.get(configuration.roles_claim) or []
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
    return Principal(user_id=user_id, org_id=org_id, roles=normalized_roles, attributes=attributes)
