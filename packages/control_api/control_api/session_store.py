"""Redis-backed opaque browser session storage."""

from __future__ import annotations

import json
import secrets
import time
from collections.abc import Callable, Mapping
from typing import Any, Protocol, cast

from execution_kernel import Principal

from .settings import read_setting


class SessionBackend(Protocol):
    """Minimal backend contract required by the session boundary."""

    def setex(self, key: str, ttl_seconds: int, value: str) -> object:
        """Store a value with an expiry."""

    def get(self, key: str) -> str | bytes | None:
        """Return a value or ``None`` when it is absent."""

    def getdel(self, key: str) -> str | bytes | None:
        """Return and delete a value atomically."""

    def delete(self, key: str) -> object:
        """Delete a value."""

    def check_ready(self) -> bool:
        """Return whether the backend is reachable."""


class RedisCommandBackend(Protocol):
    """Minimal Redis command surface used by distributed control primitives."""

    def eval(self, script: str, numkeys: int, *keys_and_args: object) -> object:
        """Evaluate an atomic server-side Redis script."""


class _RedisClient(Protocol):
    """The redis-py surface used by RedisSessionBackend."""

    def setex(self, key: str, ttl_seconds: int, value: str) -> object:
        ...

    def get(self, key: str) -> Any:
        ...

    def getdel(self, key: str) -> Any:
        ...

    def delete(self, key: str) -> object:
        ...

    def ping(self) -> object:
        ...

    def eval(self, script: str, numkeys: int, *keys_and_args: object) -> object:
        ...


class RedisSessionBackend:
    """Production Redis backend with no process-local fallback."""

    def __init__(self, client: _RedisClient) -> None:
        self._client = client

    @classmethod
    def from_environment(cls) -> RedisSessionBackend:
        url = _required_setting("ORQESTRA_SESSION_REDIS_URL")
        password = read_setting("ORQESTRA_SESSION_REDIS_PASSWORD")
        try:
            import redis
        except ImportError as exc:
            raise RuntimeError("redis-py is required for server-side sessions.") from exc

        options: dict[str, object] = {
            "decode_responses": True,
            "socket_connect_timeout": float(
                read_setting("ORQESTRA_SESSION_REDIS_CONNECT_TIMEOUT") or "2"
            ),
            "socket_timeout": float(
                read_setting("ORQESTRA_SESSION_REDIS_TIMEOUT") or "2"
            ),
        }
        if password:
            options["password"] = password
        return cls(cast(_RedisClient, redis.Redis.from_url(url, **options)))

    def setex(self, key: str, ttl_seconds: int, value: str) -> object:
        return self._client.setex(key, ttl_seconds, value)

    def get(self, key: str) -> str | bytes | None:
        return self._client.get(key)

    def getdel(self, key: str) -> str | bytes | None:
        return self._client.getdel(key)

    def delete(self, key: str) -> object:
        return self._client.delete(key)

    def check_ready(self) -> bool:
        try:
            return bool(self._client.ping())
        except Exception:
            return False

    def eval(self, script: str, numkeys: int, *keys_and_args: object) -> object:
        return self._client.eval(script, numkeys, *keys_and_args)


class OpaqueSessionStore:
    """Store session state server-side and expose only a random session ID."""

    def __init__(
        self,
        backend: SessionBackend,
        *,
        ttl_seconds: int = 3_600,
        key_prefix: str = "orqestra:session:",
        clock: Callable[[], int] = time.time_ns,
    ) -> None:
        if ttl_seconds < 1:
            raise ValueError("ttl_seconds must be positive")
        if not key_prefix:
            raise ValueError("key_prefix must not be empty")
        self._backend = backend
        self._ttl_seconds = ttl_seconds
        self._key_prefix = key_prefix
        self._clock = clock

    @classmethod
    def from_environment(cls) -> OpaqueSessionStore:
        backend = RedisSessionBackend.from_environment()
        ttl_seconds = int(read_setting("ORQESTRA_SESSION_TTL_SECONDS") or "3600")
        return cls(backend, ttl_seconds=ttl_seconds)

    def create(
        self,
        principal: Principal,
        *,
        access_token: str,
        csrf_token: str | None = None,
    ) -> tuple[str, dict[str, object]]:
        if not isinstance(access_token, str) or not access_token.strip():
            raise ValueError("access_token must be a non-empty string")
        session_id = secrets.token_urlsafe(32)
        record: dict[str, object] = {
            "user_id": principal.user_id,
            "org_id": principal.org_id,
            "roles": sorted(principal.roles),
            "attributes": dict(principal.attributes),
            "access_token": access_token,
            "csrf_token": csrf_token or secrets.token_urlsafe(32),
            "issued_at_ns": self._clock(),
        }
        self._backend.setex(
            self._key(session_id),
            self._ttl_seconds,
            json.dumps(record, separators=(",", ":"), sort_keys=True),
        )
        return session_id, record

    def load(self, session_id: str | None) -> dict[str, object] | None:
        if not session_id or len(session_id) > 256:
            return None
        raw = self._backend.get(self._key(session_id))
        if raw is None:
            return None
        try:
            value = json.loads(raw)
        except (TypeError, ValueError):
            self.revoke(session_id)
            return None
        if not isinstance(value, Mapping):
            self.revoke(session_id)
            return None
        return dict(value)

    def revoke(self, session_id: str | None) -> None:
        if session_id:
            self._backend.delete(self._key(session_id))

    def check_ready(self) -> bool:
        return self._backend.check_ready()

    @property
    def backend(self) -> SessionBackend:
        return self._backend

    @property
    def command_backend(self) -> RedisCommandBackend:
        if not isinstance(self._backend, RedisSessionBackend):
            raise RuntimeError("A Redis session backend is required.")
        return self._backend

    @property
    def ttl_seconds(self) -> int:
        return self._ttl_seconds

    def _key(self, session_id: str) -> str:
        return f"{self._key_prefix}{session_id}"


def _required_setting(name: str) -> str:
    value = read_setting(name)
    if not value:
        raise RuntimeError(f"{name} is required for server-side sessions.")
    return value

