"""Trusted principal resolution for opaque browser sessions."""

from __future__ import annotations

import secrets
from collections.abc import Mapping
from dataclasses import dataclass
from http.cookies import SimpleCookie
from urllib.parse import urlsplit

from execution_kernel import Principal

from .directory import SessionRevocations
from .session_store import OpaqueSessionStore
from .settings import read_setting as _read_setting


@dataclass(frozen=True, slots=True)
class SessionSecurityConfiguration:
    """Cookie, CSRF, and browser-origin policy for session requests."""

    secure_cookies: bool
    allowed_origins: tuple[str, ...]
    session_cookie_name: str
    csrf_cookie_name: str

    @classmethod
    def from_environment(cls) -> SessionSecurityConfiguration:
        production = _read_setting("ORQESTRA_ENVIRONMENT").lower() in {"prod", "production"}
        secure = production
        configured_secure = _read_setting("ORQESTRA_SESSION_COOKIE_SECURE")
        if configured_secure:
            secure = _parse_bool(configured_secure)
        if production and not secure:
            raise RuntimeError("Production sessions require Secure cookies.")
        origins = tuple(
            normalized
            for value in _read_setting("ORQESTRA_ALLOWED_ORIGINS").split(",")
            if (normalized := _normalize_origin(value))
        )
        if secure and not origins:
            raise RuntimeError(
                "ORQESTRA_ALLOWED_ORIGINS is required for production sessions."
            )
        if production and any(not origin.startswith("https://") for origin in origins):
            raise RuntimeError("Production sessions require HTTPS allowed origins.")
        prefix = "__Host-" if secure else ""
        return cls(
            secure_cookies=secure,
            allowed_origins=origins,
            session_cookie_name=f"{prefix}orqestra_session",
            csrf_cookie_name=f"{prefix}orqestra_csrf",
        )


class SessionPrincipalResolver:
    """Resolve and CSRF-check an authenticated opaque session."""

    def __init__(
        self,
        store: OpaqueSessionStore,
        configuration: SessionSecurityConfiguration,
        *,
        revocations: SessionRevocations | None = None,
    ) -> None:
        self._store = store
        self._configuration = configuration
        self._revocations = revocations

    def resolve(self, environ: dict[str, object]) -> Principal:
        session_id = _cookie(environ, self._configuration.session_cookie_name)
        record = self._store.load(session_id)
        if record is None:
            raise PermissionError("Authentication required.")
        if self._revocations is not None and _is_revoked(
            record, self._revocations
        ):
            self._store.revoke(session_id)
            raise PermissionError("Session is no longer valid.")
        if _is_state_changing(environ) and csrf_failure_reason(
            environ,
            record,
            self._configuration,
        ):
            raise PermissionError("CSRF validation failed.")
        return _principal_from_session(record)


def _is_revoked(
    record: Mapping[str, object], revocations: SessionRevocations
) -> bool:
    issued_at_ns = record.get("issued_at_ns")
    org_id = record.get("org_id")
    user_id = record.get("user_id")
    if (
        not isinstance(issued_at_ns, int)
        or not isinstance(org_id, str)
        or not isinstance(user_id, str)
    ):
        return True
    return revocations.is_revoked(org_id, user_id, issued_at_ns)


def csrf_failure_reason(
    environ: Mapping[str, object],
    session: Mapping[str, object],
    configuration: SessionSecurityConfiguration,
) -> str | None:
    """Return a generic reason when a cookie-authenticated request is unsafe."""

    if str(environ.get("HTTP_X_REQUESTED_WITH", "")) != "XMLHttpRequest":
        return "browser marker"
    fetch_site = str(environ.get("HTTP_SEC_FETCH_SITE", "")).lower()
    if fetch_site and fetch_site not in {"same-origin", "same-site"}:
        return "fetch metadata"
    origin = _request_origin(environ)
    if origin is None or origin not in configuration.allowed_origins:
        return "origin"
    cookie_token = _cookie(environ, configuration.csrf_cookie_name)
    header_token = environ.get("HTTP_X_CSRF_TOKEN")
    session_token = session.get("csrf_token")
    if not (
        isinstance(cookie_token, str)
        and cookie_token
        and isinstance(header_token, str)
        and header_token
        and isinstance(session_token, str)
        and session_token
    ):
        return "csrf token"
    if not (
        secrets.compare_digest(cookie_token, header_token)
        and secrets.compare_digest(cookie_token, session_token)
    ):
        return "csrf token"
    return None


def session_cookie_headers(
    session_id: str,
    record: Mapping[str, object],
    configuration: SessionSecurityConfiguration,
    *,
    max_age: int,
) -> tuple[str, str]:
    csrf_token = record.get("csrf_token")
    if not isinstance(csrf_token, str) or not csrf_token:
        raise ValueError("session is missing its CSRF token")
    secure = "; Secure" if configuration.secure_cookies else ""
    return (
        f"{configuration.session_cookie_name}={session_id}; Path=/; Max-Age={max_age}; "
        f"HttpOnly; SameSite=Lax{secure}",
        f"{configuration.csrf_cookie_name}={csrf_token}; Path=/; Max-Age={max_age}; "
        f"SameSite=Lax{secure}",
    )


def clear_session_cookie_headers(
    configuration: SessionSecurityConfiguration,
) -> tuple[str, str]:
    secure = "; Secure" if configuration.secure_cookies else ""
    return (
        f"{configuration.session_cookie_name}=; Path=/; Max-Age=0; "
        f"HttpOnly; SameSite=Lax{secure}",
        f"{configuration.csrf_cookie_name}=; Path=/; Max-Age=0; SameSite=Lax{secure}",
    )


def _principal_from_session(record: Mapping[str, object]) -> Principal:
    user_id = record.get("user_id")
    org_id = record.get("org_id")
    roles = record.get("roles", [])
    attributes = record.get("attributes", {})
    if not (
        isinstance(user_id, str)
        and user_id.strip()
        and isinstance(org_id, str)
        and org_id.strip()
        and isinstance(roles, (list, tuple, set, frozenset))
        and all(isinstance(role, str) and role.strip() for role in roles)
        and isinstance(attributes, Mapping)
    ):
        raise PermissionError("Session identity is invalid.")
    return Principal(
        user_id=user_id,
        org_id=org_id,
        roles=frozenset(role.strip().lower() for role in roles),
        attributes=dict(attributes),
    )


def _is_state_changing(environ: Mapping[str, object]) -> bool:
    return str(environ.get("REQUEST_METHOD", "GET")).upper() in {
        "POST",
        "PUT",
        "PATCH",
        "DELETE",
    }


def _request_origin(environ: Mapping[str, object]) -> str | None:
    origin = str(environ.get("HTTP_ORIGIN", "")).strip()
    if origin.lower() == "null":
        return None
    if origin:
        return _normalize_origin(origin)
    referer = str(environ.get("HTTP_REFERER", "")).strip()
    return _normalize_origin(referer, allow_path=True)


def _cookie(environ: Mapping[str, object], name: str) -> str | None:
    raw = environ.get("HTTP_COOKIE")
    if not isinstance(raw, str) or not raw:
        return None
    return cookie_value(raw, name)


def cookie_value(raw: str, name: str) -> str | None:
    cookies = SimpleCookie()
    try:
        cookies.load(raw)
    except (TypeError, ValueError):
        return None
    morsel = cookies.get(name)
    return morsel.value if morsel is not None else None


def session_id_from_environ(
    environ: Mapping[str, object],
    configuration: SessionSecurityConfiguration,
) -> str | None:
    return _cookie(environ, configuration.session_cookie_name)


def _normalize_origin(value: str, *, allow_path: bool = False) -> str | None:
    parsed = urlsplit(value.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return None
    if parsed.username or parsed.password or (
        not allow_path and parsed.path not in {"", "/"}
    ):
        return None
    return f"{parsed.scheme}://{parsed.netloc.lower()}"


def _parse_bool(value: str) -> bool:
    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes"}:
        return True
    if normalized in {"0", "false", "no"}:
        return False
    raise ValueError("ORQESTRA_SESSION_COOKIE_SECURE must be boolean.")

