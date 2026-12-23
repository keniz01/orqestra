"""Server-owned tenant/database binding resolution."""

from __future__ import annotations

from collections.abc import Mapping
from threading import RLock
from typing import Any

from .contracts import Principal, TenantBinding


class TenantResolutionError(PermissionError):
    """Raised when a principal cannot resolve the requested logical database."""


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

    def __init__(self, bindings: Mapping[tuple[str, str], TenantBinding]) -> None:
        self._lock = RLock()
        self._bindings: dict[tuple[str, str], TenantBinding] = {}
        self._version = 0
        self.replace(bindings)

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
        key = (principal.org_id, database_id)
        with self._lock:
            binding = self._bindings.get(key)
        if binding is None:
            raise TenantResolutionError("Database is not available to this tenant.")
        return binding
