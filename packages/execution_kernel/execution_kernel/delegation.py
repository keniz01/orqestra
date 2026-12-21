"""Signed, bounded authority delegated from a user to an agent.

A delegation token is a compact, HMAC-signed statement that one authenticated
user authorizes one registered agent to invoke a bounded set of capabilities
for one task until an expiry. Verification is the only path to a
:class:`~execution_kernel.contracts.DelegationContext`; callers never construct
one from unverified input.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Protocol
from uuid import uuid4

from .contracts import DelegationContext, Principal

_TOKEN_VERSION = "orq1"
_MAX_TOKEN_LENGTH = 4_096
_DEFAULT_MAX_TTL_SECONDS = 3_600
_MIN_SECRET_BYTES = 32
_PAYLOAD_FIELDS = frozenset(
    {"v", "jti", "org", "agent", "iss", "task", "caps", "iat", "exp", "appr"}
)

Clock = Callable[[], datetime]


class DelegationTokenError(ValueError):
    """Raised when a delegation token is malformed, forged, or expired."""


class DelegationDenied(PermissionError):
    """Raised when a valid token is not authorized for the requested action."""


def _required_text(value: object, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty string")
    return value.strip()


def _secret(value: bytes) -> bytes:
    if not isinstance(value, bytes) or len(value) < _MIN_SECRET_BYTES:
        raise ValueError(
            f"delegation secret must be at least {_MIN_SECRET_BYTES} bytes"
        )
    return value


def _clock(clock: Clock | None) -> Clock:
    return clock or (lambda: datetime.now(timezone.utc))


def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64decode(value: str) -> bytes:
    if not value or len(value) > _MAX_TOKEN_LENGTH:
        raise DelegationTokenError("Delegation token is malformed.")
    try:
        return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    except (ValueError, TypeError) as exc:
        raise DelegationTokenError("Delegation token is malformed.") from exc


def _signature(secret: bytes, signing_input: bytes) -> str:
    return _b64encode(hmac.new(secret, signing_input, hashlib.sha256).digest())


def _no_duplicate_keys(pairs: Sequence[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise DelegationTokenError("Delegation token is malformed.")
        result[key] = value
    return result


@dataclass(frozen=True, slots=True)
class AgentIdentity:
    """A tenant-owned agent that may receive delegated authority."""

    agent_id: str
    org_id: str
    owner_user_id: str
    allowed_capabilities: frozenset[str]
    active: bool = True

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "agent_id", _required_text(self.agent_id, "agent_id")
        )
        object.__setattr__(self, "org_id", _required_text(self.org_id, "org_id"))
        object.__setattr__(
            self, "owner_user_id", _required_text(self.owner_user_id, "owner_user_id")
        )
        capabilities = frozenset(
            _required_text(capability, "capability")
            for capability in self.allowed_capabilities
        )
        if not capabilities:
            raise ValueError("allowed_capabilities must not be empty")
        object.__setattr__(self, "allowed_capabilities", capabilities)
        if not isinstance(self.active, bool):
            raise ValueError("active must be a boolean")


class AgentRegistry(Protocol):
    """Server-owned lookup of tenant-scoped agent identities."""

    def get(self, org_id: str, agent_id: str) -> AgentIdentity | None:
        ...


@dataclass(frozen=True, slots=True)
class DelegationClaims:
    """Authenticated claims from a verified delegation token."""

    token_id: str
    org_id: str
    agent_id: str
    issuer_user_id: str
    task_id: str
    capabilities: frozenset[str]
    issued_at: datetime
    expires_at: datetime
    approval_id: str | None = None


@dataclass(frozen=True, slots=True)
class VerifiedDelegation:
    """A verified token: its claims plus the kernel-facing context."""

    claims: DelegationClaims
    context: DelegationContext


class DelegationTokenIssuer:
    """Issue signed delegation tokens for registered agents."""

    def __init__(
        self,
        secret: bytes,
        *,
        clock: Clock | None = None,
        max_ttl_seconds: int = _DEFAULT_MAX_TTL_SECONDS,
    ) -> None:
        if max_ttl_seconds < 1 or max_ttl_seconds > _DEFAULT_MAX_TTL_SECONDS:
            raise ValueError("max_ttl_seconds must be between 1 and 3600")
        self._secret = _secret(secret)
        self._clock = _clock(clock)
        self._max_ttl_seconds = max_ttl_seconds

    def issue(
        self,
        principal: Principal,
        agent: AgentIdentity,
        *,
        task_id: str,
        capabilities: Sequence[str],
        ttl_seconds: int = 300,
        approval_id: str | None = None,
    ) -> str:
        if principal.org_id != agent.org_id:
            raise DelegationDenied(
                "Agent identity belongs to another tenant."
            )
        if not agent.active:
            raise DelegationDenied("Agent identity is revoked.")
        task_id = _required_text(task_id, "task_id")
        requested = frozenset(
            _required_text(capability, "capability") for capability in capabilities
        )
        if not requested:
            raise ValueError("capabilities must not be empty")
        if not requested <= agent.allowed_capabilities:
            raise DelegationDenied(
                "Requested capabilities exceed the agent's authority."
            )
        if ttl_seconds < 1 or ttl_seconds > self._max_ttl_seconds:
            raise ValueError(
                f"ttl_seconds must be between 1 and {self._max_ttl_seconds}"
            )
        now = self._clock()
        expires_at = now + timedelta(seconds=ttl_seconds)
        payload = {
            "v": 1,
            "jti": uuid4().hex,
            "org": principal.org_id,
            "agent": agent.agent_id,
            "iss": principal.user_id,
            "task": task_id,
            "caps": sorted(requested),
            "iat": int(now.timestamp()),
            "exp": int(expires_at.timestamp()),
            "appr": approval_id.strip() if approval_id else None,
        }
        encoded = _b64encode(
            json.dumps(
                payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True
            ).encode("utf-8")
        )
        signing_input = f"{_TOKEN_VERSION}.{encoded}".encode("ascii")
        return f"{_TOKEN_VERSION}.{encoded}.{_signature(self._secret, signing_input)}"


class DelegationTokenVerifier:
    """Verify delegation tokens against the tenant-owned agent registry."""

    def __init__(
        self,
        secret: bytes,
        registry: AgentRegistry,
        *,
        clock: Clock | None = None,
        max_ttl_seconds: int = _DEFAULT_MAX_TTL_SECONDS,
    ) -> None:
        if max_ttl_seconds < 1:
            raise ValueError("max_ttl_seconds must be positive")
        self._secret = _secret(secret)
        self._registry = registry
        self._clock = _clock(clock)
        self._max_ttl_seconds = max_ttl_seconds

    def verify(
        self,
        token: str,
        *,
        capability: str,
        org_id: str | None = None,
        task_id: str | None = None,
    ) -> DelegationContext:
        return self.verify_with_claims(
            token, capability=capability, org_id=org_id, task_id=task_id
        ).context

    def verify_with_claims(
        self,
        token: str,
        *,
        capability: str,
        org_id: str | None = None,
        task_id: str | None = None,
    ) -> VerifiedDelegation:
        capability = _required_text(capability, "capability")
        claims = self._claims(token)
        if org_id is not None and claims.org_id != _required_text(org_id, "org_id"):
            raise DelegationDenied("Delegation token belongs to another tenant.")
        if capability not in claims.capabilities:
            raise DelegationDenied(
                "Delegation token does not authorize this capability."
            )
        if task_id is not None and claims.task_id != _required_text(task_id, "task_id"):
            raise DelegationDenied("Delegation token is bound to another task.")
        agent = self._registry.get(claims.org_id, claims.agent_id)
        if agent is None or agent.org_id != claims.org_id:
            raise DelegationDenied("Agent identity was not found.")
        if not agent.active:
            raise DelegationDenied("Agent identity is revoked.")
        if not claims.capabilities <= agent.allowed_capabilities:
            raise DelegationDenied(
                "Delegation token exceeds the agent's authority."
            )
        context = DelegationContext(
            agent_id=claims.agent_id,
            task_id=claims.task_id,
            allowed_capabilities=claims.capabilities,
            expires_at=claims.expires_at,
            approval_id=claims.approval_id,
        )
        return VerifiedDelegation(claims, context)

    def _claims(self, token: str) -> DelegationClaims:
        if not isinstance(token, str) or not token or len(token) > _MAX_TOKEN_LENGTH:
            raise DelegationTokenError("Delegation token is malformed.")
        parts = token.split(".")
        if len(parts) != 3 or parts[0] != _TOKEN_VERSION:
            raise DelegationTokenError("Delegation token is malformed.")
        signing_input = f"{parts[0]}.{parts[1]}".encode("ascii")
        if not hmac.compare_digest(
            _signature(self._secret, signing_input), parts[2]
        ):
            raise DelegationTokenError("Delegation token signature is invalid.")
        try:
            payload = json.loads(
                _b64decode(parts[1]).decode("utf-8"),
                object_pairs_hook=_no_duplicate_keys,
            )
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise DelegationTokenError("Delegation token is malformed.") from exc
        if not isinstance(payload, Mapping) or set(payload) != _PAYLOAD_FIELDS:
            raise DelegationTokenError("Delegation token is malformed.")
        if payload["v"] != 1:
            raise DelegationTokenError("Delegation token version is unsupported.")
        capabilities = payload["caps"]
        if (
            not isinstance(capabilities, list)
            or not capabilities
            or any(
                not isinstance(item, str) or not item for item in capabilities
            )
            or capabilities != sorted(set(capabilities))
        ):
            raise DelegationTokenError("Delegation token is malformed.")
        issued_at = payload["iat"]
        expires_at = payload["exp"]
        if (
            not isinstance(issued_at, int)
            or not isinstance(expires_at, int)
            or expires_at <= issued_at
            or expires_at - issued_at > self._max_ttl_seconds
        ):
            raise DelegationTokenError("Delegation token is malformed.")
        approval = payload["appr"]
        if approval is not None and (
            not isinstance(approval, str) or not approval
        ):
            raise DelegationTokenError("Delegation token is malformed.")
        now = self._clock()
        if now.timestamp() >= expires_at:
            raise DelegationTokenError("Delegation token has expired.")
        return DelegationClaims(
            token_id=_required_text(payload["jti"], "jti"),
            org_id=_required_text(payload["org"], "org"),
            agent_id=_required_text(payload["agent"], "agent"),
            issuer_user_id=_required_text(payload["iss"], "iss"),
            task_id=_required_text(payload["task"], "task"),
            capabilities=frozenset(capabilities),
            issued_at=datetime.fromtimestamp(issued_at, timezone.utc),
            expires_at=datetime.fromtimestamp(expires_at, timezone.utc),
            approval_id=approval,
        )
