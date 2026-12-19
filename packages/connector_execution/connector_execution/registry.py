"""Server-owned connector binding resolution."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING

from execution_kernel import Principal

from .contracts import ConnectorBinding

if TYPE_CHECKING:
    from .runner import AsyncConnector


class ConnectorResolutionError(PermissionError):
    """Raised when a principal cannot access a logical database."""


class ConnectorBindingRegistry:
    """Resolve connector bindings without accepting routing or credentials from callers."""

    def __init__(self, bindings: Mapping[tuple[str, str], ConnectorBinding]) -> None:
        self._bindings = dict(bindings)

    def resolve(self, principal: Principal, database_id: str) -> ConnectorBinding:
        binding = self._bindings.get((principal.org_id, database_id))
        if binding is None:
            raise ConnectorResolutionError("Database is not available to this tenant.")
        if binding.identity.org_id != principal.org_id or binding.identity.database_id != database_id:
            raise ConnectorResolutionError("Connector binding is inconsistent.")
        return binding


class ConnectorRegistry:
    """Register server-owned connector adapters by their allowlisted id."""

    def __init__(self, connectors: Iterable[AsyncConnector] = ()) -> None:
        self._connectors: dict[str, AsyncConnector] = {}
        for connector in connectors:
            self.register(connector)

    def register(self, connector: AsyncConnector) -> None:
        connector_id = getattr(connector, "connector_id", None)
        if not isinstance(connector_id, str) or not connector_id.strip():
            raise ValueError("connector must expose a non-empty connector_id")
        connector_id = connector_id.strip()
        if connector_id in self._connectors:
            raise ValueError(f"connector {connector_id} is already registered")
        self._connectors[connector_id] = connector

    def require(self, connector_id: str) -> AsyncConnector:
        connector = self._connectors.get(connector_id)
        if connector is None:
            raise ConnectorResolutionError(
                "Connector implementation is not registered."
            )
        return connector
