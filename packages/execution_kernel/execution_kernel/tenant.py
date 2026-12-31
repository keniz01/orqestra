"""Server-owned tenant/database binding resolution."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from time import monotonic
from typing import Protocol
from threading import RLock
from typing import Any

from .contracts import Principal, TenantBinding


class TenantResolutionError(PermissionError):
    """Raised when a principal cannot resolve the requested logical database."""


class TenantBindingRepository(Protocol):
    """Runtime-only control-plane access to tenant bindings."""

    def get_binding(self, principal: Principal, database_id: str) -> TenantBinding:
        ...

    def list_active_bindings(self, principal: Principal) -> tuple[TenantBinding, ...]:
        ...

    def get_version(self, org_id: str) -> int:
        ...


class BindingEventReader(Protocol):
    """Trusted durable event reader used by reconciliation."""

    def events_since(self, org_id: str, event_id: int) -> tuple["BindingChangeEvent", ...]:
        ...


@dataclass(frozen=True, slots=True)
class BindingChangeEvent:
    """Credential-free durable binding change notification."""

    org_id: str
    database_id: str
    configuration_version: int
    event_type: str
    occurred_at: datetime
    event_id: int = 0

    def __post_init__(self) -> None:
        if not self.org_id.strip() or not self.database_id.strip():
            raise ValueError("binding event identity must be non-empty")
        if self.configuration_version < 1:
            raise ValueError("binding event version must be positive")
        if not self.event_type.strip():
            raise ValueError("binding event type must be non-empty")
        if self.occurred_at.tzinfo is None:
            raise ValueError("binding event timestamp must include timezone information")
        if self.event_id < 0:
            raise ValueError("binding event ID must not be negative")


@dataclass(frozen=True, slots=True)
class _CachedBinding:
    binding: TenantBinding
    expires_at: float


class VersionedTenantBindingCache:
    """Bounded runtime cache; the repository remains the source of truth."""

    def __init__(self, repository: TenantBindingRepository, *, ttl_seconds: float = 5.0) -> None:
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive")
        self._repository = repository
        self._ttl_seconds = ttl_seconds
        self._lock = RLock()
        self._entries: dict[tuple[str, str], _CachedBinding] = {}
        self._cache_hits = 0
        self._cache_misses = 0

    def resolve(self, principal: Principal, database_id: str) -> TenantBinding:
        key = (principal.org_id, database_id)
        now = monotonic()
        with self._lock:
            cached = self._entries.get(key)
            if cached is not None and cached.expires_at > now:
                self._cache_hits += 1
                return cached.binding
            self._entries.pop(key, None)
            self._cache_misses += 1
        try:
            binding = self._repository.get_binding(principal, database_id)
        except Exception as exc:
            raise TenantResolutionError("Tenant binding is unavailable.") from exc
        if binding.status != "active":
            raise TenantResolutionError("Database is not available to this tenant.")
        with self._lock:
            self._entries[key] = _CachedBinding(binding, now + self._ttl_seconds)
        return binding

    def apply_event(self, event: BindingChangeEvent) -> None:
        """Invalidate only when an event is newer than the cached version."""
        key = (event.org_id, event.database_id)
        with self._lock:
            cached = self._entries.get(key)
            if cached is None or event.configuration_version <= cached.binding.configuration_version:
                return
            self._entries.pop(key, None)

    def list_active_bindings(self, principal: Principal) -> tuple[TenantBinding, ...]:
        try:
            bindings = self._repository.list_active_bindings(principal)
        except Exception as exc:
            raise TenantResolutionError("Tenant bindings are unavailable.") from exc
        now = monotonic()
        with self._lock:
            for binding in bindings:
                self._entries[(binding.org_id, binding.database_id)] = _CachedBinding(
                    binding, now + self._ttl_seconds
                )
        return bindings

    def invalidate(self, org_id: str, database_id: str) -> None:
        with self._lock:
            self._entries.pop((org_id, database_id), None)

    def cache_stats(self) -> dict[str, int]:
        """Return cache hit/miss counters for observability."""
        with self._lock:
            return {
                "cache_hits": self._cache_hits,
                "cache_misses": self._cache_misses,
                "entries": len(self._entries),
            }


def set_tenant_context(connection: Any, org_id: str) -> None:
    """Set the transaction-scoped tenant context used by forced-RLS policies.

    Every production PostgreSQL repository uses this single helper so the
    context key, statement, and fail-closed validation cannot drift. The value
    is passed through unchanged: identity is never normalized here, so a
    mismatched or blank context still fails closed at the database policy.
    """
    if not isinstance(org_id, str) or not org_id.strip():
        raise ValueError("org_id must be a non-empty string")
    connection.execute(
        "SELECT set_config('app.org_id', %s, true)",
        (org_id,),
    )


class TenantBindingRegistry:
    """Resolve logical database IDs without accepting connection details from callers."""

    def __init__(
        self,
        bindings: Mapping[tuple[str, str], TenantBinding] | TenantBindingRepository,
        *,
        ttl_seconds: float = 5.0,
    ) -> None:
        self._lock = RLock()
        self._bindings: dict[tuple[str, str], TenantBinding] = {}
        self._version = 0
        self._repository: TenantBindingRepository | None = None
        self._cache: VersionedTenantBindingCache | None = None
        if isinstance(bindings, Mapping):
            self.replace(bindings)
        else:
            self._repository = bindings
            self._cache = VersionedTenantBindingCache(bindings, ttl_seconds=ttl_seconds)

    @property
    def version(self) -> int:
        """Return the monotonically increasing registry revision."""
        with self._lock:
            return self._version

    def replace(self, bindings: Mapping[tuple[str, str], TenantBinding]) -> int:
        """Atomically replace bindings and return the new revision."""
        candidate = dict(bindings)
        if not candidate:
            raise ValueError("tenant binding registry must not be empty")
        for key, binding in candidate.items():
            if (
                not isinstance(key, tuple)
                or len(key) != 2
                or key != (binding.org_id, binding.database_id)
            ):
                raise ValueError("tenant binding key does not match its binding")
        with self._lock:
            self._bindings = candidate
            self._version += 1
            return self._version

    def resolve(self, principal: Principal, database_id: str) -> TenantBinding:
        if self._cache is not None:
            return self._cache.resolve(principal, database_id)
        key = (principal.org_id, database_id)
        with self._lock:
            binding = self._bindings.get(key)
        if binding is None:
            raise TenantResolutionError("Database is not available to this tenant.")
        if binding.status != "active":
            raise TenantResolutionError("Database is not available to this tenant.")
        return binding

    def list_active_bindings(self, principal: Principal) -> tuple[TenantBinding, ...]:
        if self._cache is not None:
            return self._cache.list_active_bindings(principal)
        with self._lock:
            return tuple(
                binding
                for (org_id, _), binding in self._bindings.items()
                if org_id == principal.org_id and binding.status == "active"
            )

    def invalidate(self, org_id: str, database_id: str) -> None:
        if self._cache is not None:
            self._cache.invalidate(org_id, database_id)

    def apply_event(self, event: BindingChangeEvent) -> None:
        if self._cache is not None:
            self._cache.apply_event(event)

    def cache_stats(self) -> dict[str, int] | None:
        """Return cache statistics, or None when backed by a static mapping."""
        if self._cache is not None:
            return self._cache.cache_stats()
        return None
