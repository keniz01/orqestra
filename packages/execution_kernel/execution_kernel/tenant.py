"""Server-owned tenant/database binding resolution."""

from __future__ import annotations

from collections.abc import Mapping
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
        self._bindings = dict(bindings)

    def resolve(self, principal: Principal, database_id: str) -> TenantBinding:
        key = (principal.org_id, database_id)
        binding = self._bindings.get(key)
        if binding is None:
            raise TenantResolutionError("Database is not available to this tenant.")
        return binding
