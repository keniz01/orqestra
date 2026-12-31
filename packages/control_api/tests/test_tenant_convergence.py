from __future__ import annotations

from datetime import datetime, timezone

from control_api.tenant_convergence import TenantBindingConvergence
from execution_kernel import BindingChangeEvent, Principal, TenantBinding, TenantBindingRegistry


class _Events:
    def __init__(self) -> None:
        self.events = [
            BindingChangeEvent(
                "org-1", "analytics", 2, "binding.disabled",
                datetime.now(timezone.utc),
                1,
            )
        ]

    def events_since(self, org_id, version):
        return tuple(event for event in self.events if event.org_id == org_id and event.configuration_version > version)

    def get_version(self, org_id):
        return 2 if org_id == "org-1" else 0


def test_reconciliation_invalidates_newer_binding_event():
    binding = TenantBinding("org-1", "analytics", "postgres", "postgresql://db", configuration_version=1)

    class _Repository:
        def get_binding(self, principal, database_id):
            return binding

        def list_active_bindings(self, principal):
            return (binding,)

        def get_version(self, org_id):
            return 1

    registry = TenantBindingRegistry(_Repository())
    principal = Principal("user-1", "org-1")
    assert registry.resolve(principal, "analytics") is binding
    convergence = TenantBindingConvergence(registry, _Events(), lambda: ("org-1",))

    convergence.reconcile_once()

    assert registry.resolve(principal, "analytics") is binding
    assert convergence.check_ready()
