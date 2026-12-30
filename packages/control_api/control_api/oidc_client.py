"""Authlib-based OIDC authorization-code client."""

from __future__ import annotations

import json
import secrets
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

from execution_kernel import Principal

from .session_store import SessionBackend
from .settings import load_json_object as _load_json_object
from .settings import read_setting as _read_setting
from .settings import required_setting as _required_setting


_DEFAULT_TENANT_CLAIM = "https://app.secure-db-access-gateway.org/tenant_id"
_DEFAULT_ROLES_CLAIM = "https://app.read-only-database-explorer.org/roles"
_DEFAULT_GROUPS_CLAIM = "groups"
_MISSING_CLAIM = object()


@dataclass(frozen=True, slots=True)
class TenantIssuer:
    """One server-owned tenant-to-issuer binding."""

    tenant_id: str
    issuer: str
    client_id: str
    client_secret: str

    def __post_init__(self) -> None:
        if not isinstance(self.tenant_id, str):
            raise ValueError("tenant_id must be a string")
        for name in ("issuer", "client_id", "client_secret"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be a non-empty string")


@dataclass(frozen=True, slots=True)
class OidcClientConfiguration:
    """Server-owned OIDC client settings."""

    issuer: str
    client_id: str
    client_secret: str
    redirect_uri: str
    scope: str = "openid profile email"
    tenant_claim: str = _DEFAULT_TENANT_CLAIM
    roles_claim: str = _DEFAULT_ROLES_CLAIM
    groups_claim: str = _DEFAULT_GROUPS_CLAIM
    role_mappings: Mapping[str, str] = field(default_factory=dict)
    tenants: tuple[TenantIssuer, ...] = ()

    def __post_init__(self) -> None:
        for field_name in ("tenant_claim", "roles_claim", "groups_claim"):
            value = getattr(self, field_name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{field_name} must be a non-empty string")
        mappings = _normalize_role_mappings(self.role_mappings)
        object.__setattr__(self, "role_mappings", mappings)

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
                or _DEFAULT_TENANT_CLAIM
            ),
            roles_claim=(
                _read_setting("ORQESTRA_OIDC_ROLES_CLAIM")
                or _DEFAULT_ROLES_CLAIM
            ),
            groups_claim=(
                _read_setting("ORQESTRA_OIDC_GROUPS_CLAIM")
                or _DEFAULT_GROUPS_CLAIM
            ),
            role_mappings=_parse_role_mappings(
                _read_setting("ORQESTRA_OIDC_ROLE_MAPPINGS")
            ),
            tenants=_parse_tenants(_read_setting("ORQESTRA_OIDC_TENANTS")),
        )
        if _read_setting("ORQESTRA_ENVIRONMENT").lower() in {"prod", "production"}:
            _validate_production_urls(configuration)
        return configuration

    @property
    def tenant_ids(self) -> tuple[str, ...]:
        return tuple(tenant.tenant_id for tenant in self.tenants)

    def tenant(self, tenant_id: str | None) -> TenantIssuer:
        """Resolve the server-owned issuer for a tenant, failing closed."""
        if not self.tenants:
            return TenantIssuer(
                tenant_id=tenant_id or "",
                issuer=self.issuer,
                client_id=self.client_id,
                client_secret=self.client_secret,
            )
        if not tenant_id:
            raise PermissionError("A tenant is required to start authentication.")
        for candidate in self.tenants:
            if candidate.tenant_id == tenant_id:
                return candidate
        raise PermissionError("The tenant has no registered identity provider.")


@dataclass(frozen=True, slots=True)
class AuthorizationRequest:
    url: str
    state: str
    nonce: str


@dataclass(frozen=True, slots=True)
class OidcState:
    """Validated single-use state: the nonce plus the tenant it was issued for."""

    nonce: str
    tenant_id: str | None = None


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

    def put(self, state: str, nonce: str, tenant_id: str | None = None) -> None:
        if not state or not nonce:
            raise ValueError("state and nonce must not be empty")
        payload: dict[str, str] = {"nonce": nonce}
        if tenant_id:
            payload["tenant_id"] = tenant_id
        self._backend.setex(
            f"{self._key_prefix}{state}",
            self._ttl_seconds,
            json.dumps(payload, separators=(",", ":")),
        )

    def consume(self, state: str | None) -> OidcState | None:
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
        if not isinstance(value, Mapping):
            return None
        nonce = value.get("nonce")
        tenant_id = value.get("tenant_id")
        if not isinstance(nonce, str) or not nonce:
            return None
        if tenant_id is not None and not isinstance(tenant_id, str):
            return None
        return OidcState(nonce=nonce, tenant_id=tenant_id or None)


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
        self._metadata: dict[str, Mapping[str, Any]] = {}

    @property
    def redirect_uri(self) -> str:
        return self._configuration.redirect_uri

    def begin(
        self,
        state_store: OidcStateStore,
        tenant_id: str | None = None,
    ) -> AuthorizationRequest:
        issuer = self._configuration.tenant(tenant_id)
        state = secrets.token_urlsafe(32)
        nonce = secrets.token_urlsafe(32)
        state_store.put(state, nonce, issuer.tenant_id or None)
        client = self._session({}, issuer)
        metadata = self._server_metadata(client, issuer)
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
        consumed = state_store.consume(state)
        if consumed is None:
            raise PermissionError("OIDC state is invalid or expired.")
        issuer = self._configuration.tenant(consumed.tenant_id)
        client = self._session({}, issuer)
        metadata = self._server_metadata(client, issuer)
        token = client.fetch_token(
            metadata["token_endpoint"],
            authorization_response=callback_url,
            state=state,
        )
        client = self._session(metadata, issuer)
        claims = _parse_id_token(client, token, consumed.nonce)
        principal = _principal_from_claims(claims, self._configuration)
        if principal is None:
            raise PermissionError("OIDC identity is missing required claims.")
        _require_registered_tenant(principal, issuer)
        access_token = token.get("access_token")
        if not isinstance(access_token, str) or not access_token:
            raise PermissionError("OIDC access token is missing.")
        return principal, access_token

    def validate_id_token(self, tenant_id: str, id_token: str) -> Mapping[str, Any]:
        """Validate an ID token against a tenant's registered issuer.

        Signature, issuer, audience, expiry, and tenant-claim binding are all
        enforced. This is the same validation the callback path performs.
        """
        if not id_token:
            raise PermissionError("OIDC ID token is missing.")
        from authlib.oidc.core import CodeIDToken

        issuer = self._configuration.tenant(tenant_id)
        client = self._session({}, issuer)
        metadata = self._server_metadata(client, issuer)
        client = self._session(metadata, issuer)
        claims = _parse_id_token(
            client,
            {"id_token": id_token},
            None,
            claims_cls=CodeIDToken,
        )
        principal = _principal_from_claims(claims, self._configuration)
        if principal is None:
            raise PermissionError("OIDC identity is missing required claims.")
        _require_registered_tenant(principal, issuer)
        return dict(claims)

    def _session(
        self,
        metadata: Mapping[str, Any],
        issuer: TenantIssuer,
    ) -> Any:
        factory = self._session_factory or _default_session_factory
        return factory(
            issuer.client_id,
            issuer.client_secret,
            scope=self._configuration.scope,
            redirect_uri=self._configuration.redirect_uri,
            server_metadata=metadata,
        )

    def _server_metadata(
        self,
        client: Any,
        issuer: TenantIssuer,
    ) -> Mapping[str, Any]:
        key = issuer.issuer.rstrip("/")
        if key not in self._metadata:
            response = client.request(
                "GET",
                key + "/.well-known/openid-configuration",
                withhold_token=True,
            )
            response.raise_for_status()
            metadata = response.json()
            if not isinstance(metadata, Mapping):
                raise RuntimeError("OIDC discovery response is malformed.")
            for name in ("authorization_endpoint", "token_endpoint"):
                if not isinstance(metadata.get(name), str) or not metadata[name]:
                    raise RuntimeError(f"OIDC discovery lacks {name}.")
            self._metadata[key] = metadata
        return self._metadata[key]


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

        def load_server_metadata(self) -> dict[str, Any]:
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
    if (
        not isinstance(user_id, str)
        or not isinstance(org_id, str)
        or not user_id.strip()
        or not org_id.strip()
    ):
        return None
    if configuration.role_mappings:
        raw_roles = _claim_value(claims, configuration.groups_claim)
        if raw_roles is _MISSING_CLAIM:
            return None
    else:
        raw_roles = _claim_value(claims, configuration.roles_claim)
        if raw_roles is _MISSING_CLAIM:
            # The original default contract used the conventional top-level
            # `roles` claim. Keep that compatibility only for the default;
            # custom claim configurations remain strictly bound.
            if configuration.roles_claim != _DEFAULT_ROLES_CLAIM:
                return None
            raw_roles = claims.get("roles", _MISSING_CLAIM)
            if raw_roles is _MISSING_CLAIM:
                return None
    if isinstance(raw_roles, str):
        if not raw_roles.strip():
            return None
        raw_roles = [raw_roles]
    if not isinstance(raw_roles, (list, tuple, set, frozenset)):
        return None
    if not all(isinstance(role, str) and role.strip() for role in raw_roles):
        return None
    if configuration.role_mappings:
        normalized_roles = frozenset(
            configuration.role_mappings[role.strip()]
            for role in raw_roles
            if role.strip() in configuration.role_mappings
        )
    else:
        normalized_roles = frozenset(
            role.strip().lower()
            for role in raw_roles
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
            return _MISSING_CLAIM
        value = value[segment]
    return value


def _normalize_role_mappings(
    mappings: Mapping[str, object],
) -> dict[str, str]:
    if not isinstance(mappings, Mapping):
        raise ValueError("role_mappings must be an object.")
    normalized: dict[str, str] = {}
    for claim, role in mappings.items():
        if (
            not isinstance(claim, str)
            or not claim.strip()
            or not isinstance(role, str)
            or not role.strip()
        ):
            raise ValueError("Role mappings require non-empty claim and role strings.")
        key = claim.strip()
        value = role.strip().lower()
        if key in normalized and normalized[key] != value:
            raise ValueError(f"Conflicting role mapping for claim: {key}.")
        normalized[key] = value
    return normalized


def _parse_role_mappings(raw: str) -> Mapping[str, str]:
    if not raw:
        return {}
    data = _load_json_object(raw, label="ORQESTRA_OIDC_ROLE_MAPPINGS")
    return _normalize_role_mappings(data)



def _parse_id_token(
    client: Any,
    token: Mapping[str, Any],
    nonce: str | None,
    *,
    claims_cls: type | None = None,
) -> Mapping[str, Any]:
    """Validate an ID token through Authlib, failing closed with one error."""
    try:
        if claims_cls is None:
            claims = client.parse_id_token(token, nonce=nonce)
        else:
            claims = client.parse_id_token(
                token, nonce=nonce, claims_cls=claims_cls
            )
    except Exception as exc:
        raise PermissionError("OIDC ID token is invalid.") from exc
    if not isinstance(claims, Mapping):
        raise PermissionError("OIDC identity claims are invalid.")
    return claims


def _parse_tenants(raw: str) -> tuple[TenantIssuer, ...]:
    """Parse the server-owned tenant issuer registry from JSON."""
    if not raw:
        return ()
    data = _load_json_object(raw, label="ORQESTRA_OIDC_TENANTS")
    entries = data.get("tenants")
    if not isinstance(entries, list) or not entries:
        raise ValueError(
            "ORQESTRA_OIDC_TENANTS must contain a non-empty tenants list."
        )
    tenants: list[TenantIssuer] = []
    for entry in entries:
        if not isinstance(entry, Mapping):
            raise ValueError("Each tenant entry must be a JSON object.")
        tenants.append(
            TenantIssuer(
                tenant_id=_tenant_field(entry, "tenant_id"),
                issuer=_tenant_field(entry, "issuer"),
                client_id=_tenant_field(entry, "client_id"),
                client_secret=_tenant_field(entry, "client_secret"),
            )
        )
    for field_name in ("tenant_id", "issuer"):
        values = [getattr(tenant, field_name) for tenant in tenants]
        if len(set(values)) != len(values):
            raise ValueError(f"Tenant {field_name} values must be unique.")
    return tuple(tenants)


def _tenant_field(entry: Mapping[str, Any], name: str) -> str:
    value = entry.get(name)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Tenant entry requires a non-empty {name}.")
    return value.strip()


def _require_registered_tenant(
    principal: Principal,
    issuer: TenantIssuer,
) -> None:
    if issuer.tenant_id and principal.org_id != issuer.tenant_id:
        raise PermissionError(
            "OIDC tenant claim does not match the registered issuer."
        )


def _validate_production_urls(configuration: OidcClientConfiguration) -> None:
    for name, value in (
        ("ORQESTRA_OIDC_ISSUER", configuration.issuer),
        ("ORQESTRA_OIDC_REDIRECT_URI", configuration.redirect_uri),
        *(
            (f"ORQESTRA_OIDC_TENANTS issuer for {tenant.tenant_id}", tenant.issuer)
            for tenant in configuration.tenants
        ),
    ):
        parsed = urlparse(value)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
        ):
            raise ValueError(f"{name} must use an HTTPS URL in production.")
